"""Adapt frozen retail evidence to the fee engine for a single taker order."""
from fractions import Fraction as F
from hashlib import sha256
import json

from app.fees.engine import Registry, calculate, kalshi_terms, quadratic_fee

from .cashflows import exact_wire as wire
from .current_dependencies import instant
from .snapshot_fee_scope import ROOT, kalshi_fee_context
from .snapshot_pair_fees import _leg_fee
from .snapshot_polymarket_fee import CUTOVER, NOVEMBER_25_CUTOVER, NOVEMBER_25_TIERS, STANDARD_TIERS, order_fee, quantity_grid
from .snapshot_conservative import prophetx_public_fee


def _fills(levels):
    return [dict(price=wire(price), quantity=wire(quantity)) for price, quantity in levels]


def _same_entry(audits, field, stake=0, *, conservative=False):
    amounts = {F(audit[field]) - stake for audit in audits if audit.get(field) is not None}
    if not amounts or any(audit.get(field) is None for audit in audits):
        raise ValueError('unit_fee_schedule_unverified')
    if len(amounts) != 1 and not conservative:
        raise ValueError('unit_fee_retail_rounding_or_tier_unverified')
    charge = max(amounts)
    selected = next(audit for audit in audits if F(audit[field]) - stake == charge)
    return charge, F(0), {}, selected['trace']


def retail_order(row, terms, cost, fee):
    if not fee.get('available'):
        raise ValueError('unit_fee_schedule_unverified')
    evidence = fee.get('evidence') or {}
    if evidence.get('database_fee_rule'):
        from app.fees.pricing import order
        return order(row, evidence['database_fee_rule'], cost, terms)
    venue = row['venue']
    provider = (row.get('source') or {}).get('provider')
    estimated = terms.get('evidence_class') == 'public_estimate'
    native = venue == provider and venue in ('kalshi', 'polymarket_us')
    if estimated and (terms.get('pricing_model') == 'posted_price' and not native or venue == 'prophetx'):
        def evaluated(levels, stake):
            quantity = stake / cost if terms['kind'] == 'stake' else sum(q for _, q in levels)
            audit = _leg_fee(row, stake=stake, price=cost, quantity=quantity,
                             receipts={'win': quantity, 'loss': F(0)}, allow_fractional=True)
            if not audit['available']:
                raise ValueError('unit_fee_schedule_unverified')
            cash = dict(settlement_fee_usd=audit['settlement_usd'])
            reserve = F(audit.get('reserve_usd', '0'))
            if reserve:
                cash['reserve_release'] = {state: wire(F(value) / reserve)
                                           for state, value in audit['reserve_released_usd'].items()}
            return F(audit['at_fill_usd']), reserve, cash, audit.get('rounding_trace')
        evaluated.win_fee_bounds = lambda: _estimated_win_fee_bounds(row, fee, cost)
        return evaluated, evidence, None
    if venue == 'novig' and provider == 'sportsgameodds' and fee.get('classification') == 'exact_public':
        # This reviewed pregame zero is independent of amount. _leg_fee
        # verifies the exact catalog link, witness price, phase and schedule.
        quantity = F(fee['quantity'])
        proof = _leg_fee(row, stake=cost * quantity, price=cost, quantity=quantity,
                         receipts={'win': quantity, 'loss': F(0)})
        if proof['available'] and F(proof['at_fill_usd']) == 0 and (
                (evidence.get('catalog_fee_terms') or {}).get('charged') == 'WHEN_LIVE'
                or evidence.get('basis') == 'reviewed_retail_pregame_straight'):
            def evaluated(_legs, _stake):
                return F(0), F(0), {}, proof['rounding_trace']
            evaluated.win_fee_bounds = lambda: (F(0), F(0))
            return evaluated, evidence, F(0)
    if terms.get('order_type') != 'taker' or fee.get('liquidity_role') != 'taker':
        raise ValueError('unit_fee_order_type_unverified')
    if venue == provider == 'polymarket_us' and evidence.get('order_inserted_at'):
        # The sealed fee has already validated exact market, side and unit.
        # Use the entire ordered fill, with one rounding/fee history per order.
        if F(evidence['acquired_price_usd']) != cost or evidence['market_id'] != row['source']['native_market_id']:
            raise ValueError('unit_fee_schedule_unverified')
        when = evidence['order_inserted_at']
        values = (row.get('fee_applicability') or {}).get('retail', {}).get('values') or {}
        if values.get('orderPriceMinTickSize') is not None:
            tick = F(values['orderPriceMinTickSize'])
            if tick <= 0 or any(F(leg['price']) % tick for leg in terms['asks']):
                raise ValueError('unit_fill_depth_conflict')
        elif not estimated:
            raise ValueError('unit_fill_depth_conflict')
        grid=quantity_grid(row)
        tiers = (NOVEMBER_25_TIERS if evidence.get('published_effective_from') == NOVEMBER_25_CUTOVER
                 else STANDARD_TIERS if instant(when) >= instant(CUTOVER) else (STANDARD_TIERS[0],))
        def evaluated(levels, stake):
            return _same_entry([order_fee(evidence['market_id'], inserted_at=when,
                evaluated_at=when, fills=_fills(levels), tier=tier,grid=grid) for tier in tiers], 'entry_fees',
                conservative=estimated)
        coefficient = F('0.0695') if instant(when) < instant(CUTOVER) else max(map(F, tiers))
        evaluated.win_fee_bounds = lambda: (quadratic_fee(coefficient, F(1), cost), F('0.005'))
        # Cost upper bounds suffice to find the legal fill. If fees differ
        # across public tiers there, report the missing tier instead.
        if len(tiers) > 1 and not estimated:
            def bounded(levels, stake):
                return _same_entry([order_fee(evidence['market_id'], inserted_at=when, evaluated_at=when,
                    fills=_fills(levels), tier=tiers[0],grid=grid)], 'entry_fees')
            evaluated.sizing_bound = bounded
        return evaluated, dict(evidence, public_tiers_considered=list(tiers)), None
    if venue == provider == 'kalshi' and evidence.get('path'):
        body = (ROOT / evidence['path']).read_bytes()
        if sha256(body).hexdigest() != evidence['sha256']:
            raise ValueError('unit_fee_schedule_unverified')
        context, registry, verified = kalshi_fee_context(row, evidence, instant(row['captured_at']), body=json.loads(body))
        if evidence.get('metadata_revision') != verified['metadata_revision']:
            raise ValueError('unit_fee_schedule_unverified')
        registry = Registry(registry)
        account=evidence.get('account_profile')
        precisions=(account['balance_precision'],) if account else ('0.0001','0.01')
        def audits(levels):
            fills = [dict(fill, order_id='modeled-order', fill_id=str(i), role='taker', unit='contracts')
                     for i, fill in enumerate(_fills(levels))]
            return [calculate(dict(context, balance_precision=precision, fills=fills,
                applicability_evidence=row['fee_applicability']), registry) for precision in precisions]
        def evaluated(levels, stake):
            return _same_entry(audits(levels), 'entry_cash_requirement', stake, conservative=estimated)
        def bounded(levels, stake):
            receipts = audits(levels)
            if any(audit['entry_cash_requirement'] is None for audit in receipts):
                raise ValueError('unit_fee_schedule_unverified')
            return max(F(audit['entry_cash_requirement']) for audit in receipts) - stake, F(0), {}, receipts[0]['trace']
        evaluated.sizing_bound = bounded
        def win_fee_bounds():
            rule = registry.select('kalshi', 'event_contract', context['trade_time'])
            multiplier = F(kalshi_terms(context, context['trade_time'])['fee_multiplier'])
            rate = quadratic_fee(F(rule['coefficient']), F(1), cost, multiplier)
            return rate, max(map(F, precisions)) + F('0.000001')
        evaluated.win_fee_bounds = win_fee_bounds
        return evaluated, dict(evidence, balance_precisions_considered=list(precisions)), None
    if venue == 'prophetx' and (evidence.get('straight_taker_coefficient') is not None
            or row['league'] == 'NHL' and evidence.get('nhl_taker_coefficient') is not None):
        def evaluated(levels, stake):
            model = prophetx_public_fee(row, at=row['captured_at'], review=evidence,
                                        quantity=sum(q for _, q in levels), fills=[(q, p) for p, q in levels])
            if not model['available']:
                raise ValueError('unit_fee_schedule_unverified')
            return F(model['trade_fee_usd']), F(0), {}, model['details']['rounding_trace']
        evaluated.win_fee_bounds = lambda: _estimated_win_fee_bounds(row, fee, cost)
        return evaluated, evidence, None
    raise ValueError('unit_fee_schedule_unverified')


def _estimated_win_fee_bounds(row, fee, cost):
    evidence, cashflows = fee['evidence'], fee['fee_cashflows']
    venue = row['venue']
    if cashflows.get('held_reserve_usd') and F(cashflows['held_reserve_usd']):
        raise ValueError('fixed_profit_fee_rounding_unverified')
    if venue == 'prophetx':
        if 'winning_settlement_usd' in cashflows:
            return F(evidence['fee_rate']) * (1 - cost), F('0.01')
        if row['league'] == 'NHL' and evidence.get('nhl_taker_coefficient') is not None:
            return quadratic_fee(F(evidence['nhl_taker_coefficient']), F(1), cost), F('0.005')
        if evidence.get('straight_taker_coefficient') is not None:
            return quadratic_fee(F(evidence['straight_taker_coefficient']), F(1), cost), F('0.005')
    if (venue == 'novig' and row['source']['provider'] == 'sportsgameodds'
            and (evidence.get('basis') == 'reviewed_retail_pregame_straight'
                 or (evidence.get('catalog_fee_terms') or {}).get('charged') == 'WHEN_LIVE')):
        return F(0), F(0)
    raise ValueError('fixed_profit_fee_rounding_unverified')
