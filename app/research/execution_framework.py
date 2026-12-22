"""Disarmed strategy configuration and a durable mock/Paper order lifecycle."""

from collections import Counter
from datetime import timedelta
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from fractions import Fraction
import os
import re
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
from psycopg.types.json import Jsonb

from app.fees.engine import rounded
from app.research.novig_paper_execution import (
    PAPER_ENVIRONMENT, PAPER_KEY_ID, NovigPaper, PaperProbeTooLarge, SubmissionUncertain, paper_connection,
)
from app.storage.store import hashed, now, stamp

MARKETS = ('moneyline', 'spread', 'total')
DOLLAR_FIELDS = ('per_order_budget', 'per_game_budget', 'open_exposure_budget', 'daily_loss_limit')
STRATEGY_FIELDS = (
    'name', 'version', 'execution', 'scope', 'leagues', 'depth_policy', 'venue_policy', 'venue_allowlist',
    'allowed_venues', 'minimum_ev', 'sizing_mode', 'target_profit_usd', 'portfolios', 'variants',
    'portfolio_rule', 'market_scope', 'analysis_phase', 'odds_min', 'odds_max',
    'start_date', 'end_date', 'activation_at', 'expires_at', 'experiment_policy',
    'variant', 'market_families', 'pregame_window_seconds',
)
FINAL = frozenset(('filled', 'canceled', 'rejected'))
MOCK = 'mock'
MOCK_CHECKS = [
    'timeout_after_acceptance', 'restart_reconciliation', 'partial_fill',
    'replayed_fills', 'stop_blocks_new_intents', 'reconciliation_after_stop',
]
MOCK_MARKET = uuid5(NAMESPACE_URL, 'predict:mock:novig:market')
MOCK_OUTCOME = uuid5(NAMESPACE_URL, 'predict:mock:novig:outcome')
MOCK_ACCOUNT = uuid5(NAMESPACE_URL, 'predict:mock:novig:account')
FEE_GRID = Decimal('0.00001')
NATIVE_PAYOUT = Decimal('0.01')


class ExecutionStopped(ValueError):
    """Stop blocks fresh intents and dispatches."""


def _decimal(value, label):
    if not isinstance(value, (str, int, Decimal)) or not re.fullmatch(r'\d{1,12}(?:\.\d{1,18})?', str(value)):
        raise ValueError(f'Choose a decimal value for {label}.')
    return Decimal(value)


def _as_decimal(value):
    return format(value.normalize(), 'f') if value else '0'


def _canonical_risk(changes, defaults):
    if not isinstance(changes, dict) or changes.keys() - defaults.keys():
        raise ValueError('Provide supported execution risk settings only.')
    values = dict(defaults, **changes)
    for key in DOLLAR_FIELDS:
        if values[key] is not None:
            amount = _decimal(values[key], key.replace('_', ' '))
            if amount <= 0 or amount != amount.quantize(Decimal('.01')):
                raise ValueError('Dollar limits must be positive and use whole cents.')
            values[key] = _as_decimal(amount)
    for key in ('minimum_ev', 'price_movement_limit'):
        if values[key] is not None:
            amount = _decimal(values[key], key.replace('_', ' '))
            if amount > 1:
                raise ValueError('EV and price limits must be between 0 and 100% of their respective basis.')
            values[key] = _as_decimal(amount)
    eligible = values['eligible_markets']
    if (not isinstance(eligible, list) or not eligible or any(v not in MARKETS for v in eligible)
            or len(set(eligible)) != len(eligible)):
        raise ValueError('Choose one or more supported markets.')
    values['eligible_markets'] = [m for m in MARKETS if m in eligible]
    cutoff = values['pregame_cutoff_seconds']
    if type(cutoff) is not int or not 0 <= cutoff <= 86400:
        raise ValueError('Choose a pregame cutoff between 0 and 86400 seconds.')
    return values


def _public_configuration(row):
    if row:
        return dict(row, created_at=row['created_at'].isoformat())
    return None


def _campaign_strategy(db, campaign_id):
    row = db.execute('SELECT payload FROM public.paper_campaign WHERE id=%s', (campaign_id,)).fetchone()
    if not row:
        raise KeyError('Select a saved paper experiment.')
    payload = row['payload']
    return {key: payload[key] for key in STRATEGY_FIELDS if key in payload}


def _latest_configuration(db, campaign_id):
    return db.execute('''SELECT * FROM public.execution_configuration WHERE campaign_id=%s
                         ORDER BY version DESC LIMIT 1''', (campaign_id,)).fetchone()


def _default_risk(strategy):
    try:
        minimum = _as_decimal(Decimal(strategy['minimum_ev']))
    except (InvalidOperation, KeyError):
        # Some immutable campaign versions persisted the minimum as an exact ratio.
        exact = Fraction(strategy.get('minimum_ev', '0.03'))
        minimum = _as_decimal(Decimal(exact.numerator) / Decimal(exact.denominator))
    return dict(dict.fromkeys(DOLLAR_FIELDS), minimum_ev=minimum, price_movement_limit=None,
                eligible_markets=[m for m in MARKETS if m in strategy.get('market_families', MARKETS)],
                pregame_cutoff_seconds=0)


def _mock_id(configuration_id):
    return uuid5(NAMESPACE_URL, 'predict:mock:execution-validation:v1:' + configuration_id)


def _mock_validation(db, config):
    if not config:
        return None
    row = db.execute('''SELECT i.id,i.state,i.venue_order_id,i.filled_quantity,i.actual_fee
        FROM public.execution_order_intent i
        WHERE i.id=%s AND i.environment='mock' AND i.state='filled'
          AND EXISTS (SELECT 1 FROM public.execution_order_event e
                      WHERE e.intent_id=i.id AND e.event_key='mock_validation_passed')''',
        (_mock_id(config['id']),)).fetchone()
    return (dict(verified=True, intent_id=str(row['id']), order_id=str(row['venue_order_id']),
                 state=row['state'], filled_quantity=row['filled_quantity'], actual_fee=str(row['actual_fee']),
                 checks=MOCK_CHECKS) if row else None)


def _paper_connection(db):
    status = paper_connection()
    if status['state'] == 'configured_unverified':
        try:
            account = UUID(os.environ[PAPER_KEY_ID])
        except ValueError:
            return dict(status, state='unavailable')
        row = db.execute("""SELECT i.id,i.venue_order_id,i.filled_quantity,i.actual_cost,i.actual_fee,
                   max(f.recorded_at) AS at,count(*) AS fill_count
            FROM public.execution_order_intent i
            JOIN public.execution_order_event f ON f.intent_id=i.id AND f.kind='fill'
            WHERE i.environment='novig_paper' AND i.connection_id=%s AND i.venue_order_id IS NOT NULL
              AND i.state='filled' AND i.filled_quantity=i.native_quantity
              AND EXISTS (SELECT 1 FROM public.execution_order_event s WHERE s.intent_id=i.id
                          AND s.kind='order_snapshot' AND s.evidence->>'status'='FILLED')
            GROUP BY i.id ORDER BY at DESC,i.id LIMIT 1""", (account,)).fetchone()
        if row:
            status.update(state='saved_verification', verified_at=row['at'].isoformat(),
                          intent_id=str(row['id']), order_id=str(row['venue_order_id']),
                          filled_quantity=row['filled_quantity'], fill_count=row['fill_count'],
                          actual_cost=_as_decimal(row['actual_cost']), actual_fee=_as_decimal(row['actual_fee']))
    return status


async def check_paper_connection(status):
    """An explicit owner recheck reads against the same retained fill when present."""
    if status['state'] in ('credentials_missing', 'unavailable'):
        return status
    try:
        adapter = NovigPaper()
        if status['state'] == 'saved_verification':
            record = await adapter.probe(status['order_id'])
            if (record.get('orderId') != status['order_id'] or record.get('clientId') != status['intent_id']
                    or record.get('status') != 'FILLED' or record.get('remaining') != 0
                    or record.get('qty') != status['filled_quantity']):
                raise ValueError('The saved Paper fill is unavailable for signed readback.')
            checked_at = now()
            return dict(status, state='verified', checked_at=checked_at, last_verified_at=checked_at)
        await adapter.probe()
    except (TimeoutError, httpx.TimeoutException):
        return dict(status, state='unavailable', checked_at=now(), check_reason='timeout')
    except PaperProbeTooLarge:
        return dict(status, state='unavailable', checked_at=now(), check_reason='response_too_large')
    except (httpx.HTTPError, OSError, ValueError, TypeError):
        return dict(status, state='unavailable', checked_at=now(), check_reason='readback_unavailable')
    checked_at = now()
    return dict(status, state='accessible_unverified', checked_at=checked_at, last_verified_at=checked_at)


def preview(db, campaign_id):
    strategy = _campaign_strategy(db, campaign_id)
    row = _latest_configuration(db, campaign_id)
    return dict(configuration=_public_configuration(row), strategy=strategy,
                risk=row['risk'] if row else _default_risk(strategy), supported_markets=list(MARKETS),
                paper_connection=_paper_connection(db), mock_validation=_mock_validation(db, row))


def save_preview(db, campaign_id, risk=None):
    # Serializes version allocation without locking or modifying the source experiment.
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ('execution-config:' + campaign_id,))
        previous = preview(db, campaign_id)
        config = previous['configuration']
        risk = _canonical_risk({} if risk is None else risk, previous['risk'])
        if config is None or risk != config['risk']:
            version = config['version'] + 1 if config else 1
            db.execute('''INSERT INTO public.execution_configuration(id,campaign_id,version,strategy,risk)
                          VALUES (%s,%s,%s,%s,%s)''',
                       (hashed(['execution_configuration', campaign_id, version]), campaign_id, version,
                        Jsonb(previous['strategy']), Jsonb(risk)))
        return preview(db, campaign_id)


def settings(db):
    from app.collection.current_policy import novig_only
    if novig_only():
        from .novig_paper_automation import reserved_cash
        # Reconciliation remains available without exposing campaign history.
        return dict(paper_connection=_paper_connection(db), paper_automation=None,
                    live_configurations=[], simulated_reserve=reserved_cash(db))
    rows = db.execute('''SELECT DISTINCT ON (campaign_id) * FROM public.execution_configuration
                         ORDER BY campaign_id,version DESC''').fetchall()
    from .novig_paper_automation import control
    return dict(paper_connection=_paper_connection(db), paper_automation=control(db),
                live_configurations=[_public_configuration(row) for row in rows])


def _limit_price(price):
    value = _decimal(price, 'limit price')
    grid = Decimal('.001') if value <= Decimal('.050') or value >= Decimal('.950') else Decimal('.005')
    if not 0 < value < 1 or value % grid:
        raise ValueError('Choose a limit price on the Novig order grid.')
    return value


def modeled_fee(terms, phase, price, quantity, *, taker=True):
    """Use the exact fill price/VWAP and round a charged v3 fill up to a millicent."""
    if phase not in ('OPEN_PREGAME', 'OPEN_INGAME', 'DELAYED'):
        raise ValueError('A verified tradable phase is required to model Novig execution fees.')
    rate = terms['live' if phase in ('OPEN_INGAME', 'DELAYED') else 'preGame']
    if not taker or rate is None:
        return Decimal(0)
    coefficient = _decimal(rate['coefficient'], 'fee coefficient')
    if coefficient > 1:
        raise ValueError('The fee coefficient exceeds the supported cash-bound formula.')
    price = Fraction(price)
    fee = Fraction(coefficient) * price * (1 - price) * quantity * Fraction(NATIVE_PAYOUT)
    charged = rounded(fee, Fraction(FEE_GRID), ROUND_CEILING)
    return Decimal(charged.numerator) / Decimal(charged.denominator)


def max_fee_price(limit):
    # P(1-P) peaks at one half, which can be inside the allowed fill range.
    return min(limit, Decimal('.5'))


def _connection(db, configuration_id, environment):
    if environment not in (MOCK, PAPER_ENVIRONMENT):
        raise ValueError('Execution supports only mock and Novig Paper environments.')
    if environment == PAPER_ENVIRONMENT:
        campaign = db.execute('SELECT campaign_id FROM public.execution_configuration WHERE id=%s',
                              (configuration_id,)).fetchone()
        if campaign is None:
            raise ValueError('Save a disarmed execution configuration first.')
        # A risk edit creates a new version but cannot clear an earlier Paper Stop.
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))',
                   ('execution-paper-stop:' + campaign['campaign_id'],))
        prior = db.execute('''SELECT EXISTS(
            SELECT 1 FROM public.execution_control c
            JOIN public.execution_configuration v ON v.id=c.configuration_id
            WHERE v.campaign_id=%s AND c.environment=%s AND c.stopped) AS stopped''',
            (campaign['campaign_id'], environment)).fetchone()
    else:
        prior = {'stopped': False}
    db.execute('''INSERT INTO public.execution_control(configuration_id,environment,stopped)
                  VALUES (%s,%s,%s) ON CONFLICT DO NOTHING''', (configuration_id, environment, prior['stopped']))
    current = db.execute('''SELECT stopped FROM public.execution_control
                            WHERE configuration_id=%s AND environment=%s FOR UPDATE''',
                         (configuration_id, environment)).fetchone()
    return {'stopped': prior['stopped'] or current['stopped']}


def stop(db, configuration_id, environment):
    with db.transaction():
        _connection(db, configuration_id, environment)
        db.execute('''UPDATE public.execution_control SET stopped=true
                      WHERE configuration_id=%s AND environment=%s''', (configuration_id, environment))


def _record(db, intent_id, key, kind, evidence, *, order_id=None, fill_id=None):
    row = db.execute('''INSERT INTO public.execution_order_event
         (intent_id,event_key,kind,venue_order_id,venue_fill_id,evidence)
         VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (intent_id,event_key) DO NOTHING
         RETURNING event_key''', (intent_id, key, kind, order_id, fill_id, Jsonb(evidence))).fetchone()
    if row is None:
        known = db.execute('''SELECT kind,venue_order_id,venue_fill_id,evidence
            FROM public.execution_order_event WHERE intent_id=%s AND event_key=%s''',
            (intent_id, key)).fetchone()
        if known != dict(kind=kind, venue_order_id=order_id, venue_fill_id=fill_id, evidence=evidence):
            raise ValueError('Conflicting execution event replay.')


def _order(db, intent_id, *, lock=False):
    sql = 'SELECT * FROM public.execution_order_intent WHERE id=%s'
    return db.execute(sql + (' FOR UPDATE' if lock else ''), (intent_id,)).fetchone()


def create_intent(db, *, intent_id, configuration_id, environment, market_id, outcome_id, connection_id,
                  limit_price, native_quantity, expires_at, fee_terms, phase, evidence_reference, at=None,
                  time_in_force='GTT'):
    """Use server-resolved evidence. Caller commits the intent before dispatch."""
    at = stamp(at or now())
    expires_at = stamp(expires_at)
    price = _limit_price(limit_price)
    if type(native_quantity) is not int or not 0 < native_quantity <= 2147483647:
        raise ValueError('Choose a valid number of native contracts.')
    if not isinstance(evidence_reference, str) or not evidence_reference:
        raise ValueError('An evidence reference is required.')
    intent_id, market_id, outcome_id, connection_id = map(
        lambda value: UUID(str(value)), (intent_id, market_id, outcome_id, connection_id))
    if time_in_force not in ('GTT', 'FOK') or time_in_force == 'FOK' and environment != PAPER_ENVIRONMENT:
        raise ValueError('Choose a supported execution time in force.')
    estimated = modeled_fee(fee_terms, phase, price, native_quantity)
    # Every execution fill rounds once. Reserving one rounded fee per
    # contract bounds the charge even if the order matches in many fills.
    fee_bound = modeled_fee(fee_terms, phase,
                            max_fee_price(price) if time_in_force == 'FOK' else price, 1) * native_quantity
    maximum = price * native_quantity * NATIVE_PAYOUT + fee_bound
    evidence = dict(reference=evidence_reference, fee_terms=fee_terms, phase=phase, payout_usd='0.01')
    contract = dict(configuration_id=configuration_id, environment=environment, market_id=market_id,
                    outcome_id=outcome_id, connection_id=connection_id, limit_price=price,
                    native_quantity=native_quantity, expires_at=expires_at, estimated_fee=estimated,
                    maximum_cash=maximum, evidence_reference=evidence, time_in_force=time_in_force)
    with db.transaction():
        control = _connection(db, configuration_id, environment)
        existing = _order(db, intent_id)
        if existing:
            if any(existing[key] != value for key, value in contract.items()):
                raise ValueError('The saved intent has different order terms.')
            return existing
        if control['stopped']:
            raise ExecutionStopped('Execution is stopped.')
        if at >= expires_at:
            raise ValueError('Choose a future intent expiry.')
        return db.execute('''INSERT INTO public.execution_order_intent (id, configuration_id, environment,
            market_id,outcome_id,connection_id,limit_price,native_quantity,expires_at,estimated_fee,maximum_cash,
            evidence_reference,created_at,time_in_force)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *''',
            (intent_id, configuration_id, environment, market_id, outcome_id, connection_id,
             price, native_quantity, expires_at, estimated, maximum, Jsonb(evidence), at, time_in_force)).fetchone()


def _match_adapter(order, adapter):
    if (order is None or order['environment'] != adapter.environment
            or order['connection_id'] != adapter.connection_id):
        raise ValueError('Execution adapter and intent environments must match.')


def dispatch(connect, intent_id, adapter, *, at=None, validate=None, send_by=None):
    """Claim a single placement attempt durably, then cross the transport boundary."""
    with connect() as db, db.transaction():
        previous = _order(db, intent_id)
        _match_adapter(previous, adapter)
        control = _connection(db, previous['configuration_id'], adapter.environment)
        order = _order(db, intent_id, lock=True)
        if order['state'] != 'queued' or order['dispatched_at'] is not None:
            return order
        if adapter.environment == PAPER_ENVIRONMENT:
            db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))',
                       ('execution-paper-dispatch:' + str(adapter.connection_id),))
            uncertain = db.execute('''SELECT 1 FROM public.execution_order_intent i
                JOIN public.execution_configuration c ON c.id=i.configuration_id
                WHERE i.environment=%s AND (
                    i.connection_id=%s OR (i.time_in_force='FOK' AND c.campaign_id=(
                        SELECT campaign_id FROM public.execution_configuration WHERE id=%s)))
                  AND (i.state='needs_reconciliation' OR (i.time_in_force='FOK' AND i.state='queued'))
                  AND i.dispatched_at IS NOT NULL AND i.id<>%s LIMIT 1''',
                (adapter.environment, adapter.connection_id, order['configuration_id'], intent_id)).fetchone()
        else:
            uncertain = False
        at = stamp(at or now())
        if order['time_in_force'] == 'FOK' and (not validate or send_by is None):
            raise ValueError('FOK requires a fresh campaign validation and send deadline.')
        code = ('stopped' if control['stopped'] else 'expired' if at >= order['expires_at']
                else 'paper_reconciliation_hold' if uncertain and validate else None)
        if uncertain and not code:
            raise ValueError('Reconcile the unresolved Novig Paper attempt before dispatching another.')
        if not code and validate:
            code, send_by = validate(db, order, send_by)
            at = stamp(now())
            if not code and at >= min(order['expires_at'], send_by):
                code = 'paper_evidence_expired'
        if code:
            _record(db, intent_id, 'local_rejection', 'rejected', {'code': code})
            return db.execute('''UPDATE public.execution_order_intent SET state='rejected'
                                 WHERE id=%s RETURNING *''', (intent_id,)).fetchone()
        db.execute('''UPDATE public.execution_order_intent SET state='needs_reconciliation',dispatched_at=%s
                      WHERE id=%s''', (at, intent_id))
        _record(db, intent_id, 'dispatch_started', 'dispatch_started', {'at': at.isoformat()})
        if adapter.environment == PAPER_ENVIRONMENT:
            from . import result_scope

            result_scope.schedule_execution(db, intent_id)
    try:
        if send_by is not None:
            # A Stop or shorter cutoff can commit after the durable claim.
            # Keep the second guard adjacent to transport and record a known
            # no-send when it fails. A crash here remains uncertain.
            with connect() as db, db.transaction():
                control = _connection(db, order['configuration_id'], adapter.environment)
                if control['stopped']:
                    code = 'stopped'
                else:
                    code, send_by = validate(db, order, send_by)
                # Keep the schedule, quote and Stop fences through the bounded
                # request so another process cannot invalidate them before POST.
                response = (dict(code=code, unsent=True) if code
                            else adapter.place(order, at=at, send_by=send_by))
        else:
            response = adapter.place(order, at=at)
    except SubmissionUncertain:
        response = None
    with connect() as db, db.transaction():
        current = _order(db, intent_id, lock=True)
        if response is None:
            _record(db, intent_id, 'dispatch_uncertain', 'needs_reconciliation', {})
            return current
        order_id = response.get('order_id')
        if current['venue_order_id'] and current['venue_order_id'] != order_id:
            raise ValueError('Venue order confirmation conflicts with reconciled order.')
        state = 'queued' if order_id else 'rejected'
        _record(db, intent_id, 'venue_submission_response', state,
                {'code': response.get('code'), 'unsent': response.get('unsent', False)}, order_id=order_id)
        if current['state'] != 'needs_reconciliation' or current['venue_order_id']:
            return current
        return db.execute('''UPDATE public.execution_order_intent SET state=%s,venue_order_id=%s
                             WHERE id=%s RETURNING *''', (state, order_id, intent_id)).fetchone()


def _fill_evidence(order, order_id, fill):
    fill_id = UUID(fill['fillId'])
    quantity = fill['qty']
    if (UUID(fill['orderId']) != order_id or UUID(fill['marketId']) != order['market_id']
            or UUID(fill['outcomeId']) != order['outcome_id']
            or fill.get('clientId', str(order['id'])) != str(order['id'])
            or type(quantity) is not int or quantity <= 0
            or order.get('time_in_force') != 'FOK' and quantity > order['native_quantity']
            or order.get('time_in_force') == 'FOK' and 'fee' not in fill
            or type(fill['taker']) is not bool or type(fill['ts']) is not int):
        raise ValueError('Fee-bearing fill does not match the saved order.')
    cost = _decimal(fill['cost'], 'fill cost')
    fee = _decimal(fill.get('fee', '0'), 'actual fee')
    if not 0 < cost < quantity * NATIVE_PAYOUT or fee % FEE_GRID:
        raise ValueError('Venue fill money is outside the native contract format.')
    exact_vwap = Fraction(cost) / (quantity * Fraction(NATIVE_PAYOUT))
    vwap = Decimal(exact_vwap.numerator) / Decimal(exact_vwap.denominator)
    phase = fill.get('phase') if order['environment'] == MOCK else None
    expected = (modeled_fee(order['evidence_reference']['fee_terms'], phase, exact_vwap, quantity, taker=fill['taker'])
                if phase else None)
    evidence = dict(quantity=quantity, cost=_as_decimal(cost), actual_fee=_as_decimal(fee),
                    vwap=_as_decimal(vwap), vwap_ratio=str(exact_vwap), taker=fill['taker'], matched_ms=fill['ts'],
                    phase_at_match=phase, modeled_fee=None if expected is None else _as_decimal(expected),
                    fee_difference=None if expected is None else str(fee - expected),
                    over_limit=exact_vwap > Fraction(order['limit_price']),
                    unexpected_maker_fee=bool(fee and not fill['taker']),
                    source='mock' if order['environment'] == MOCK else 'novig_paper_portfolio_fills')
    return fill_id, evidence


def _verify_wallet(adapter, order, order_id, venue_state, fills):
    evidence = dict(_fill_evidence(order, order_id, fill) for fill in fills)
    if (venue_state != 'FILLED' or len(evidence) != len(fills) or not evidence
            or sum(fill['quantity'] for fill in evidence.values()) != order['native_quantity']):
        raise ValueError('The signed Paper result does not contain the complete fill.')
    expected = Counter()
    for fill_id, fill in evidence.items():
        expected[(str(fill_id), 'FILL', -Decimal(fill['cost']))] += 1
        if Decimal(fill['actual_fee']):
            expected[(str(fill_id), 'FEE', -Decimal(fill['actual_fee']))] += 1
    times = [fill['matched_ms'] for fill in evidence.values()]
    transactions = adapter.wallet_transactions(starts_after=min(times) - 1,
                                              starts_before=int(stamp(now()).timestamp() * 1000) + 1)
    references = {str(fill_id) for fill_id in evidence}
    try:
        observed = Counter((row['ref'], row['kind'], Decimal(row['amount'])) for row in transactions
                           if row.get('ref') in references and row.get('kind') in ('FILL', 'FEE'))
    except (InvalidOperation, KeyError, TypeError):
        raise ValueError('Novig Paper returned an invalid wallet debit.') from None
    if observed != expected:
        raise ValueError('Signed Paper wallet debits do not match the fill cost and fee.')
    return evidence.keys()


def reconcile(connect, intent_id, adapter, *, verify_wallet=False):
    """Only signed wallet reads or deterministic mock records supply fills."""
    with connect() as db, db.transaction():
        order = _order(db, intent_id)
        _match_adapter(order, adapter)
        if verify_wallet and (order['environment'] != PAPER_ENVIRONMENT or order['dispatched_at'] is None):
            raise ValueError('Select an existing dispatched Novig Paper intent.')
        if order['dispatched_at'] is None:
            return order
    result = adapter.read(order)
    if result is None:
        if verify_wallet:
            raise ValueError('The saved Paper order is unavailable for signed readback.')
        return order
    record, fills = result
    order_id = UUID(record['orderId'])
    remaining = record['remaining']
    venue_state = record['status']
    if (record.get('clientId') != str(intent_id) or UUID(record['marketId']) != order['market_id']
            or UUID(record['outcomeId']) != order['outcome_id']
            or _limit_price(record['price']) != order['limit_price'] or record['qty'] != order['native_quantity']
            or type(remaining) is not int or not 0 <= remaining <= order['native_quantity']
            or venue_state not in ('PENDING', 'OPEN', 'FILLED', 'CANCELED', 'REJECTED')):
        raise ValueError('Venue order evidence does not match the saved intent.')
    fok = order['time_in_force'] == 'FOK'
    if fok and record.get('tif') != 'FOK':
        raise ValueError('Signed order time in force differs from the saved FOK.')
    verified_fills = _verify_wallet(adapter, order, order_id, venue_state, fills) if verify_wallet else None
    with connect() as db, db.transaction():
        current = _order(db, intent_id, lock=True)
        if current['venue_order_id'] and current['venue_order_id'] != order_id:
            raise ValueError('Venue order reconciliation conflict.')
        for fill in fills:
            fill_id, evidence = _fill_evidence(current, order_id, fill)
            _record(db, intent_id, str(fill_id), 'fill', evidence, order_id=order_id, fill_id=fill_id)
        rows = db.execute('''SELECT venue_fill_id,evidence FROM public.execution_order_event
                   WHERE intent_id=%s AND kind='fill' ''', (intent_id,)).fetchall()
        if verified_fills is not None and {row['venue_fill_id'] for row in rows} != verified_fills:
            raise ValueError('The signed fill listing differs from the saved Paper ledger.')
        ledger = [row['evidence'] for row in rows]
        quantity = sum(f['quantity'] for f in ledger)
        cost = sum((Decimal(f['cost']) for f in ledger), Decimal(0))
        fee = sum((Decimal(f['actual_fee']) for f in ledger), Decimal(0))
        total = current['native_quantity']
        outside_limit = (quantity > total or cost + fee > current['maximum_cash']
                         or any(f['over_limit'] or f['unexpected_maker_fee'] for f in ledger))
        checksum = dict(status=venue_state, remaining=remaining, order_id=str(order_id))
        if fok:
            reason = record.get('rejectReason') or record.get('reason')
            if isinstance(reason, str):
                checksum['reason'] = reason[:256]
        _record(db, intent_id, 'snapshot:' + hashed(checksum), 'order_snapshot', checksum, order_id=order_id)
        # A derived filled state requires the corresponding fee-bearing records.
        if outside_limit:
            _record(db, intent_id, 'venue_execution_limit_conflict', 'needs_reconciliation',
                    {'code': 'venue_execution_limit_conflict'}, order_id=order_id)
            state = 'needs_reconciliation'
        elif fok:
            if venue_state == 'FILLED' and remaining == 0 and quantity == total:
                state = 'filled'
            elif venue_state in ('REJECTED', 'CANCELED') and quantity == 0 and remaining in (0, total):
                state = 'rejected' if venue_state == 'REJECTED' else 'canceled'
            elif venue_state == 'PENDING' and quantity == 0 and remaining == total:
                state = 'queued'
            else:
                _record(db, intent_id, 'fok_conflict:' + hashed(checksum), 'needs_reconciliation',
                        dict(checksum, code='paper_fok_inconsistent'), order_id=order_id)
                state = 'needs_reconciliation'
        elif current['state'] in FINAL:
            state = current['state']
        elif quantity == total:
            state = 'filled'
        elif venue_state == 'FILLED' or (venue_state == 'OPEN' and remaining != total - quantity):
            state = 'needs_reconciliation'
        elif venue_state == 'OPEN':
            state = 'partially_filled' if quantity else 'open'
        elif venue_state == 'PENDING':
            state = current['state'] if current['state'] in ('open', 'partially_filled') else 'queued'
        elif venue_state == 'CANCELED':
            state = 'canceled'
        else:
            state = 'needs_reconciliation' if quantity else 'rejected'
        return db.execute('''UPDATE public.execution_order_intent SET
            venue_order_id=%s,state=%s,filled_quantity=%s,actual_cost=%s,actual_fee=%s WHERE id=%s RETURNING *''',
            (order_id, state, quantity if fok else min(quantity, total), cost, fee, intent_id)).fetchone()


class DeterministicMock:
    """Fixed wallet snapshots for the explicit, owner-triggered execution validation."""

    environment = MOCK
    connection_id = MOCK_ACCOUNT

    def __init__(self, stage='open', *, timeout=True):
        self.stage = stage
        self.timeout = timeout
        self.placements = 0

    def place(self, order, *, at):
        _match_adapter(order, self)
        self.placements += 1
        if self.timeout:
            raise SubmissionUncertain('Deterministic timeout after acceptance.')
        return dict(order_id=self._order_id(order))

    def _order_id(self, order):
        return uuid5(order['id'], 'mock-order')

    def read(self, order):
        _match_adapter(order, self)
        matched = order['dispatched_at']
        if matched is None:
            return None
        portion = order['native_quantity'] // 2
        order_id = self._order_id(order)
        quantities = {'open': [], 'partial': [portion],
                      'filled': [portion, order['native_quantity'] - portion]}[self.stage]
        identity = dict(orderId=str(order_id), clientId=str(order['id']), marketId=str(order['market_id']),
                        outcomeId=str(order['outcome_id']))
        record = dict(identity, price=_as_decimal(order['limit_price']), qty=order['native_quantity'],
                      remaining=order['native_quantity'] - sum(quantities),
                      status='FILLED' if self.stage == 'filled' else 'OPEN')
        fills = []
        for i, qty in enumerate(quantities):
            price = Decimal('.46') if i == 0 else Decimal('.465')
            phase = 'OPEN_PREGAME'
            fee = modeled_fee(order['evidence_reference']['fee_terms'], phase, price, qty)
            fills.append(dict(identity, fillId=str(uuid5(order_id, f'fill:{i}')), qty=qty,
                              cost=_as_decimal(qty * price * NATIVE_PAYOUT), fee=_as_decimal(fee),
                              taker=True, ts=int(matched.timestamp() * 1000) + i + 1, phase=phase))
        return record, fills


def verify_mock(connect, campaign_id):
    """Run the same durable lifecycle used by Paper without calling a venue."""
    # Serialize against configuration edits while allowing each stage to
    # commit independently. Closing the session releases the lock on failure.
    with connect() as lock:
        lock.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", ('execution-config:' + campaign_id,))
        return _verify_mock(connect, campaign_id)


def _verify_mock(connect, campaign_id):
    with connect() as db, db.transaction():
        before = preview(db, campaign_id)
        config = before['configuration']
        if config is None:
            raise ValueError('Save a disarmed configuration before running the mock.')
        if before['mock_validation']:
            return before
        intent_id = _mock_id(config['id'])
        existing = _order(db, intent_id)
        at = existing['created_at'] if existing else stamp(now())
        contract = dict(configuration_id=config['id'], environment=MOCK, market_id=MOCK_MARKET,
                        outcome_id=MOCK_OUTCOME, connection_id=MOCK_ACCOUNT, limit_price='0.47',
                        native_quantity=100, expires_at=at + timedelta(minutes=1),
                        fee_terms=dict(preGame=dict(coefficient='0.03'), live=dict(coefficient='0.06')),
                        phase='OPEN_PREGAME', evidence_reference='deterministic_mock_validation_v1', at=at)
        create_intent(db, intent_id=intent_id, **contract)
    initial = DeterministicMock()
    sent = dispatch(connect, intent_id, initial, at=at)
    if sent['state'] not in ('needs_reconciliation', 'open', 'partially_filled', 'filled'):
        raise ValueError('Mock validation did not retain an uncertain or reconciled intent.')
    dispatch(connect, intent_id, initial, at=at)
    if initial.placements > 1:
        raise ValueError('Mock validation attempted a duplicate placement.')
    # Reopen from the durable intent in a new adapter and database session.
    reconcile(connect, intent_id, DeterministicMock())
    partial = reconcile(connect, intent_id, DeterministicMock('partial'))
    replay = reconcile(connect, intent_id, DeterministicMock('partial'))
    if (not (partial['filled_quantity'] == 50 and partial['state'] == 'partially_filled'
             or partial['filled_quantity'] == 100 and partial['state'] == 'filled')
            or replay['filled_quantity'] != partial['filled_quantity']):
        raise ValueError('Mock validation did not preserve the partial-fill replay.')
    with connect() as db, db.transaction():
        stop(db, config['id'], MOCK)
    try:
        with connect() as db, db.transaction():
            create_intent(db, intent_id=uuid5(intent_id, 'blocked-by-stop'), **contract)
    except ExecutionStopped:
        pass
    else:
        raise ValueError('Mock Stop allowed a fresh intent.')
    filled = reconcile(connect, intent_id, DeterministicMock('filled'))
    if filled['state'] != 'filled' or filled['filled_quantity'] != 100 or filled['actual_fee'] != Decimal('.00747'):
        raise ValueError('Mock validation did not record the expected fee-bearing fills.')
    with connect() as db, db.transaction():
        events = db.execute('''SELECT count(*) AS count FROM public.execution_order_event
            WHERE intent_id=%s AND event_key IN ('dispatch_started','dispatch_uncertain')''', (intent_id,)).fetchone()
        if events['count'] != 2:
            raise ValueError('Mock validation did not retain the timeout evidence.')
        _record(db, intent_id, 'mock_validation_passed', 'validation', {'checks': MOCK_CHECKS},
                order_id=filled['venue_order_id'])
        return preview(db, campaign_id)
