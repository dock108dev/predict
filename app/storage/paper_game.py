"""Permanent reviewer fill fence. Stops and rule edits cannot free an occurrence."""
from datetime import timezone

from psycopg import Rollback

from .store import hashed, stamp


def aliases(original):
    """Match an occurrence even when either vendor replaces its identifier.

    Retain both clocks for a reviewed schedule correction. A team pairing
    alone cannot identify a particular rematch.
    """
    game, event = original['game_link'], original['record']['event']
    keys = {hashed(['game', game['canonical_game_id']]),
            hashed(['sportsgameodds', game['sgo_event_id']]),
            hashed(['native', original['row']['venue'], event['id']])}
    for field in ('native_start', 'sgo_start', 'sgo_prior_start', 'sgo_original_start'):
        if value := game.get(field):
            keys.add(hashed(['schedule', event['competition'], game['roles'],
                             stamp(value).astimezone(timezone.utc).isoformat()]))
    return keys


def purchased(db, originals):
    keys = set().union(*(aliases(o) for o in originals))
    return bool(db.execute('SELECT 1 FROM public.paper_game_claim WHERE occurrence=ANY(%s) LIMIT 1',
                           (list(keys),)).fetchone())


def try_fill(db, job, persist):
    """Reserve all aliases and persist together, including expiry after lock wait."""
    keys = sorted(aliases(job['original']))
    with db.transaction() as savepoint:
        saved = db.execute("""INSERT INTO public.paper_game_claim(occurrence,observation_id)
            SELECT alias,%s FROM unnest(%s::text[]) AS alias ORDER BY alias
            ON CONFLICT DO NOTHING""", (job['id'], keys))
        if saved.rowcount != len(keys):
            reason = 'already_filled'
            raise Rollback(savepoint)
        if persist('filled', 'filled')['status'] == 'filled':
            return
        reason = 'execution_expired'
        raise Rollback(savepoint)
    persist('abstained', reason)
