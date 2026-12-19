"""Read and size the exact Paper counterpart to a committed Production quote."""

from fractions import Fraction as F

import httpx

from app.comparison.execution_contract import expected
from app.diagnostics import failure
from app.storage.native_trading_quote import NOVIG_PRODUCTION_SOURCE
from app.storage.store import stamp

from .novig_paper_automation import (
    Skip, _clock, paper_limit_plans, paper_plan_evidence, paper_source, resolve_paper,
)
from .novig_paper_execution import NovigPaper, PAPER_ENVIRONMENT
from .paper_price_audit import _quote_identity


def _approval(approved, full_size):
    cost, receipt, limit = (approved.get(key) for key in
                            ('modeled_stake_usd', 'modeled_win_receipt_usd', 'limit_price'))
    if cost is None or receipt is None or limit is None:
        return None
    cost, limit, receipt = F(cost), F(limit), F(receipt)
    if not 0 < cost < receipt or not 0 < limit < 1:
        return None
    effective = cost / receipt
    reason = None
    if full_size is None:
        reason = 'paper_insufficient_depth'
    elif full_size['limit'] > limit:
        reason = 'paper_price_movement_limit'
    elif full_size['effective_price'] > effective:
        reason = 'paper_effective_price_worse'
    elif full_size['maximum_cash'] > cost:
        reason = 'paper_cost_ceiling'
    return dict(matches=reason is None, reason=reason, limit=str(limit), effective_price=str(effective),
                cash_commitment_usd=str(cost), modeled_ev=approved.get('modeled_net_ev'))


def _check_inputs(book, record):
    market = _quote_identity(book)
    selection = expected(record)
    native = record['quote']['source']
    proofs = book.get('receipts') or ()
    line = None if market['line'] is None else F(market['line'])
    expected_line = None if selection['signed_line'] is None else F(selection['signed_line'])
    if (market['venue'] != 'novig' or native['provider'] != 'novig'
            or not proofs or proofs[0].get('source') != NOVIG_PRODUCTION_SOURCE
            or any(market[key] != native['native_'+key] for key in ('event_id', 'market_id', 'outcome_id'))
            or any(market[key] != selection[key] for key in ('family', 'period'))
            or market['side'] != selection['selected_side'] or line != expected_line
            or stamp(market['native_start_at']) != stamp(selection['starts_at'])):
        raise Skip('paper_source_identity_unverified')
    return dict(market=market, expected=selection, league=selection['league'])


def check_paper_quote(book, record, reference, *, approved=None, adapter_factory=NovigPaper):
    """Read the Paper catalog and book and model $25 net win at the verified limits."""
    started = _clock()
    result = dict(environment=PAPER_ENVIRONMENT, evidence_kind='paper_book_read',
                  started_at=started.isoformat(), status='coverage_gap', reason=None)
    try:
        identity = _check_inputs(book, record)
        source = paper_source(record)
        try:
            adapter = adapter_factory()
        except (OSError, ValueError) as error:
            raise Skip('paper_connection_unavailable') from error
        levels, expires = resolve_paper(adapter, identity, source, result)
        if _clock() >= expires:
            raise Skip('paper_evidence_expired')

        probability = None
        if reference is not None:
            try:
                candidate = F(reference['probability'])
                if 0 < candidate < 1:
                    probability = candidate
            except (ArithmeticError, KeyError, TypeError, ValueError):
                pass
        result['reference_status'] = 'modeled_with_saved_reference' if probability is not None else 'unavailable'
        result['fair_probability'] = None if probability is None else str(probability)

        plans = tuple(paper_limit_plans(levels, result['fee_terms'], target=F(25), probability=probability))
        full_size = next((plan for plan in plans if plan['quantity'] is not None
                          and plan['depth'] >= plan['quantity']), None)
        best_ask = paper_plan_evidence(plans[0]) if plans else None
        result['sizing'] = dict(
            basis='net_win', target_profit_usd='25',
            best_ask_ev=None if best_ask is None else best_ask['ev'],
            full_size=paper_plan_evidence(full_size) if full_size else None,
            full_size_supported=full_size is not None,
            reason=None if full_size else 'paper_insufficient_depth',
            limits_checked=[paper_plan_evidence(plan) for plan in plans],
            approval=_approval(approved, full_size) if approved is not None else None,
        )
        result['status'] = 'observed'
    except Skip as error:
        result['reason'] = str(error)
    except httpx.HTTPError:
        result['reason'] = 'paper_catalog_or_book_unavailable'
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError) as error:
        failure(__name__, 'paper_quote_check', error)
        result['reason'] = ('paper_publication_stale' if str(error) == 'paper_publication_stale'
                            else 'paper_evidence_unverified')
    finished = _clock()
    result.update(observed_at=finished.isoformat(), elapsed_seconds=(finished - started).total_seconds())
    return result
