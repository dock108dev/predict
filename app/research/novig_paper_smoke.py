"""Operator-only, one-contract Novig Paper placement and reconciliation."""

import argparse
from datetime import timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from app.research import execution_framework as execution
from app.research.novig_paper_execution import NovigPaper
from app.storage.store import connect, now, stamp


def run(connect, adapter, campaign_id, market_id, outcome_id, price):
    """Resume the same exact Paper smoke intent on every invocation."""
    price = execution._limit_price(price)
    market_id, outcome_id = UUID(str(market_id)), UUID(str(outcome_id))
    with connect() as db, db.transaction():
        config = execution.preview(db, campaign_id)['configuration']
        if config is None:
            raise ValueError('Save a disarmed configuration for this campaign first.')
        identity = uuid5(NAMESPACE_URL, f'predict:novig-paper-smoke:{campaign_id}:{adapter.connection_id}:'
                         f'{market_id}:{outcome_id}:{execution._as_decimal(price)}')
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', (str(identity),))
        intent = execution._order(db, identity)
        if intent is None:
            market = adapter.market(market_id)
            at = stamp(now())
            intent = execution.create_intent(db, intent_id=identity, configuration_id=config['id'],
                environment=adapter.environment, market_id=market_id, outcome_id=outcome_id,
                connection_id=adapter.connection_id, limit_price=price, native_quantity=1,
                expires_at=at + timedelta(seconds=30), fee_terms=market['fee'], phase='OPEN_PREGAME',
                evidence_reference='novig_paper_smoke:signed_catalog', at=at)
    current = execution.dispatch(connect, intent['id'], adapter)
    if current['dispatched_at'] is not None:
        current = execution.reconcile(connect, intent['id'], adapter)
    return current


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--campaign', required=True, help='Source paper campaign with saved disarmed configuration')
    parser.add_argument('--market', required=True, help='Market ID from the Novig Paper catalog')
    parser.add_argument('--outcome', required=True, help='Outcome ID inside that Paper market')
    parser.add_argument('--price', required=True, help='Decimal limit on the Novig price grid')
    args = parser.parse_args()
    try:
        order = run(connect, NovigPaper(), args.campaign, args.market, args.outcome, args.price)
    except (KeyError, ValueError) as exc:
        parser.exit(1, f'Paper verification could not run. {exc}\n')
    print(f'Paper intent {order["id"]}. State {order["state"]}. Venue order {order["venue_order_id"]}. '
          f'Filled {order["filled_quantity"]}/{order["native_quantity"]}. Fee ${order["actual_fee"]}.')
    return 0 if order['state'] in ('open', 'partially_filled', 'filled', 'canceled') else 1


if __name__ == '__main__':
    raise SystemExit(main())
