"""Permanent reviewer fill fence. Stops and rule edits cannot free an occurrence."""
from datetime import timezone

from psycopg import Rollback
from psycopg.types.json import Jsonb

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
    return keys | _schedules(game, event['competition'])


def _schedules(game, competition):
    keys = set()
    for field in ('native_start', 'sgo_start', 'sgo_prior_start', 'sgo_original_start'):
        if value := game.get(field):
            keys.add(hashed(['schedule', competition, game.get('roles'),
                             stamp(value).astimezone(timezone.utc).isoformat()]))
    return keys


def _legacy_exposure(db, originals):
    """Earlier fills lack claims. Compare immutable identities without importing them.

    Stop serializes with execution before a new owner can start. Check again
    on final execution for pending work crossing a worker upgrade.
    """
    events = list({o['game_link']['sgo_event_id'] for o in originals})
    if db.execute("""SELECT 1 FROM public.ev_experiment_game g
        JOIN public.paper_first_decision d ON d.game_id=g.id
        WHERE g.provider='sportsgameodds' AND g.source_event_id=ANY(%s)
          AND d.state='trade' LIMIT 1""", (events,)).fetchone():
        return True
    games = list({o['game_link']['canonical_game_id'] for o in originals})
    native = {(o['row']['venue'], o['record']['event']['id']) for o in originals}
    # Look only at earlier owners. A rematch with another date, even with
    # the same roles, cannot pass the exact schedule alias comparison.
    rows = db.execute("""SELECT o.venue, o.original->'game_link' AS link,
            o.original#>>'{row,canonical_game_id}' AS game,
            o.original#>>'{record,event,id}' AS event,
            o.original#>'{record,event,competition}' AS competition
        FROM public.availability_run r
        JOIN public.verified_paper_attempt p ON p.run_id=r.id AND p.status='filled'
        JOIN public.availability_observation o ON o.id=p.observation_id
        WHERE r.settings->>'version' IS DISTINCT FROM 'markets-2'
          AND (o.original#>>'{row,canonical_game_id}'=ANY(%s)
            OR o.original#>>'{game_link,sgo_event_id}'=ANY(%s)
            OR o.original#>>'{record,event,id}'=ANY(%s)
            OR o.original#>'{game_link,roles}'=%s)""",
        (games, events, [event for _, event in native], Jsonb(originals[0]['game_link']['roles'])))
    schedules = set().union(*(_schedules(o['game_link'], o['record']['event']['competition']) for o in originals))
    for row in rows:
        link = row['link'] or {}
        if (row['game'] in games or link.get('sgo_event_id') in events
                or (row['venue'], row['event']) in native
                or schedules.intersection(_schedules(link, row['competition']))):
            return True
    return False


def purchased(db, originals):
    keys = set().union(*(aliases(o) for o in originals))
    return bool(db.execute('SELECT 1 FROM public.paper_game_claim WHERE occurrence=ANY(%s) LIMIT 1',
                           (list(keys),)).fetchone()) or _legacy_exposure(db, originals)


def try_fill(db, job, persist):
    """Reserve all aliases and persist together, including expiry after lock wait."""
    if _legacy_exposure(db, [job['original']]):
        persist('abstained', 'already_filled')
        return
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
