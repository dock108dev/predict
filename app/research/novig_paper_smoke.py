"""Verify a previously dispatched Novig Paper intent against its signed wallet."""

import argparse
from uuid import UUID

import httpx

from app.research import execution_framework as execution
from app.research.novig_paper_execution import NovigPaper
from app.storage.store import connect


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reconcile-intent', type=UUID, required=True, help='Dispatched Paper intent to verify')
    args = parser.parse_args()
    try:
        order = execution.reconcile(connect, args.reconcile_intent, NovigPaper(), verify_wallet=True)
    except (httpx.HTTPError, OSError, KeyError, ValueError, TypeError):
        parser.exit(1, 'Paper verification could not confirm the requested result. Check the scoped connection and saved intent.\n')
    print(f'Paper intent {order["id"]}. State {order["state"]}. Venue order {order["venue_order_id"]}. '
          f'Filled {order["filled_quantity"]}/{order["native_quantity"]}. '
          f'Cost ${order["actual_cost"]}. Fee ${order["actual_fee"]}.')
    if order['state'] == 'filled':
        print('Signed Paper wallet debits match the saved fill cost and fee.')
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
