"""Read and size the exact Paper counterpart to a committed Production quote."""

import asyncio
from fractions import Fraction as F
from time import monotonic

import httpx

from app.collection.novig_v3_public import MAX_BODY
from app.comparison.execution_contract import expected
from app.diagnostics import failure
from app.storage.native_trading_quote import NOVIG_PRODUCTION_SOURCE
from app.storage.store import stamp

from .novig_paper_automation import (
    Skip, _clock, paper_limit_plans, paper_plan_evidence, paper_source, resolve_paper,
)
from .novig_paper_execution import NovigPaper, PAPER_ENVIRONMENT
from .paper_price_audit import _quote_identity


class _PaperQuoteReader(NovigPaper):
    """Limit a verification turn to signed Paper catalog reads."""

    def __init__(self, kickoff):
        super().__init__()
        self.kickoff = kickoff
        self.deadline = monotonic() + 10
        # Exact event and book reads also need room for paginated listings.
        self.remaining_requests = 10

    def _request(self, method, path, *, query=None, body=None, timeout=8):
        if method != 'GET' or body is not None or not path.startswith('/v3/catalog/'):
            raise Skip('paper_quote_read_only')
        if not self.remaining_requests:
            raise Skip('paper_quote_request_budget')
        remaining = min(self.deadline - monotonic(), (self.kickoff - _clock()).total_seconds())
        if remaining <= 0:
            raise Skip('paper_quote_read_timeout')
        self.remaining_requests -= 1
        try:
            return asyncio.run(self._catalog_read(path, query, min(timeout, remaining)))
        except (TimeoutError, httpx.TimeoutException) as error:
            raise Skip('paper_quote_read_timeout') from error

    async def _catalog_read(self, path, query, timeout):
        url, headers, _ = self._signed_request('GET', path, query=query)
        headers['Accept-Encoding'] = 'identity'
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=timeout) as client:
                async with client.stream('GET', url, headers=headers) as response:
                    response.raise_for_status()
                    if response.headers.get('content-encoding', 'identity').lower() != 'identity':
                        raise Skip('paper_publication_encoding_unsupported')
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > MAX_BODY:
                            raise Skip('paper_publication_too_large')
                        body.extend(chunk)
                    return httpx.Response(response.status_code, headers=response.headers,
                                          content=bytes(body), request=response.request)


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


def check_paper_quote(book, record, reference, *, approved=None, adapter_factory=None):
    """Read the Paper catalog and book and model $25 net win at the verified limits."""
    started = _clock()
    result = dict(environment=PAPER_ENVIRONMENT, evidence_kind='paper_book_read',
                  started_at=started.isoformat(), status='coverage_gap', reason=None)
    try:
        identity = _check_inputs(book, record)
        kickoff = stamp(identity['expected']['starts_at'])
        if started >= kickoff:
            raise Skip('not_pregame')
        source = paper_source(record)
        try:
            adapter = _PaperQuoteReader(kickoff) if adapter_factory is None else adapter_factory()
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
