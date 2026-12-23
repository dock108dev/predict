"""One prospective paper decision per economic selection and venue."""
from fractions import Fraction

from .store import hashed

POLICY = 'first-full-v1'


def selection_key(row):
    # A replacement ticker or different spelling of the same rational line
    # cannot produce another attempt. Venue is part of the economic test.
    try:
        family = row['family']
        if (family not in ('moneyline', 'spread', 'total') or not row['canonical_game_id']
                or not row['side'] or not row['period']):
            return None
        line = None if family == 'moneyline' else str(Fraction(row['line']))
        return hashed([row['venue'], row['canonical_game_id'], row['period'], family, row['side'], line])
    except (KeyError, ArithmeticError, ValueError, TypeError):
        return None


def enroll(db, run, row, identity):
    """Run under the publication fence in the same transaction as detection."""
    if row['liquidity'].get('size_status') != 'full_size':
        return 'paper_partial'
    pick = selection_key(row)
    if not pick:
        return 'paper_identity_unverified'
    inserted = db.execute("""INSERT INTO public.verified_paper_attempt(observation_id,run_id,pick)
        VALUES (%s,%s,%s) ON CONFLICT (run_id,pick) DO NOTHING""", (identity, run['id'], pick))
    return None if inserted.rowcount else 'paper_duplicate'
