"""Freeze a single cross-venue cohort and join its checks before execution."""
from datetime import datetime
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.comparison import main_first
from .store import encoded, hashed, stamp


def _candidate(o):
    original, result = o['original'], o['result'] or {}
    row = original['row']
    classification = original['classification']
    reason = None if o['disposition'] == 'confirmed' else result.get('reason') or o['disposition']
    terms = result.get('liquidity') or {}
    return dict(id=row['id'], observation_id=str(o['id']), revision=row['revision'], venue=row['venue'],
                family=row['family'], side=row['side'], line=row['line'], role=classification['role'],
                anchor=classification['anchor'], distance=classification['distance'],
                probability=(result.get('reference') or {}).get('probability'), ev=terms.get('modeled_net_ev'),
                risk=terms.get('modeled_stake_usd'), expected=terms.get('modeled_expected_profit_usd'),
                effective_odds=terms.get('effective_odds'), reason=reason)


def comparison(rows):
    candidates = [_candidate(o) for o in rows]
    winner, reason = main_first.choose(candidates)
    # Missing checks are not negative economic evidence. Only a known
    # alternate can never displace an independently confirmed main.
    for candidate, o in zip(candidates, rows, strict=True):
        if o['disposition'] in ('confirmed','price_moved','insufficient_depth','edge_below_threshold'):
            continue
        if winner and winner['role'] == 'main' and candidate['role'] == 'alternate':
            continue
        winner, reason = None, 'comparison_incomplete'
        break
    return dict(candidates=candidates, winner=winner['id'] if winner else None, reason=reason,
                unchanged_failures=rows[0]['original'].get('unchanged_failures', []),
                cutoff=rows[0]['original']['cutoff'])


def resolve(db):
    """Recover a finished cohort even if the final verifier died after COMMIT."""
    from .main_measurements import RESULT_LIMIT

    with db.transaction():
        run = db.execute("""SELECT id FROM public.availability_run
            WHERE stopped_at IS NULL AND settings->>'paper_policy'=%s
            FOR NO KEY UPDATE SKIP LOCKED""", (main_first.POLICY,)).fetchone()
        if not run:
            return
        ready = db.execute("""SELECT o.episode FROM public.availability_observation o
            LEFT JOIN public.verified_paper_attempt p ON p.observation_id=o.id
            WHERE o.run_id=%s GROUP BY o.episode
            HAVING count(p.observation_id)=0 AND bool_and(o.persisted_at IS NOT NULL)
            ORDER BY min(o.id)""", (run['id'],)).fetchall()
        for item in ready:
            rows = db.execute("""SELECT id,original,result,disposition,venue FROM public.availability_observation
                WHERE run_id=%s AND episode=%s ORDER BY id FOR UPDATE""",
                (run['id'], item['episode'])).fetchall()
            decision = comparison(rows)
            selected = next((o for o in rows if o['original']['row']['id'] == decision['winner']), rows[0])
            game = selected['original']['row']['canonical_game_id']
            if len(encoded(dict(selected['result'], decision=decision))) > RESULT_LIMIT:
                decision = dict(winner=None, reason='decision_capacity', cutoff=decision['cutoff'])
            db.execute("""UPDATE public.availability_observation SET result=result || %s
                WHERE id=%s""", (Jsonb(dict(decision=decision)), selected['id']))
            waiting = decision['winner'] is not None
            db.execute("""INSERT INTO public.verified_paper_attempt
                (observation_id,run_id,pick,main_game,status,reason,finished_at)
                VALUES (%s,%s,%s,%s,%s,%s,CASE WHEN %s THEN NULL ELSE clock_timestamp() END)""",
                (selected['id'],run['id'],hashed([game,str(item['episode'])]),game,
                 'waiting' if waiting else 'abstained', None if waiting else decision['reason'], waiting))
            if waiting:
                db.execute("SELECT pg_notify('predict_availability',%s)", (selected['venue'],))


def enroll(db, run, game, at: datetime, originals, *, capacity=None):
    """Serialize via the active run and the budget counter in repeatable read.

    No attempt can be retried while one cohort lacks a terminal paper verdict.
    The partial unique index also fences two competing execution claims.
    """
    from .main_measurements import reserve

    if not originals:
        return
    previous = db.execute("""SELECT o.id,o.episode,o.original->>'economic_key' economic_key,
            o.disposition,o.result#>>'{decision,winner}' AS winner,p.status,p.finished_at
        FROM public.availability_observation o
        LEFT JOIN public.verified_paper_attempt p ON p.observation_id=o.id
        WHERE o.run_id=%s AND o.original->>'paper_policy'='main-first-v1'
          AND o.original#>>'{row,canonical_game_id}'=%s ORDER BY o.id""", (run['id'], game)).fetchall()
    if previous:
        # Sample the reason separately from candidate economics. None of
        # these outcomes consumes an attempt or starts independent checks.
        if any(o['status'] == 'filled' for o in previous):
            return 'already_filled'
        finished = {o['episode']:o['finished_at'] for o in previous if o['status'] in ('abstained','unfilled')}
        if any(o['episode'] not in finished for o in previous):
            return 'comparison_pending'
        if not run.get('markets') and at < max(finished.values()) + main_first.COOLDOWN:
            return 'comparison_cooldown'
        # A disappeared peer or a different ticker alone cannot reopen a
        # game. Retest a previously successful but unselected peer against
        # genuinely new terms, never an unchanged rejection or failed fill.
        current = {o['economic_key'] for o in originals}
        if not current.difference(o['economic_key'] for o in previous):
            return 'comparison_unchanged'
        failures = {o['economic_key']: str(o['id']) for o in previous
                    if o['disposition'] != 'confirmed' or o['winner']}
        omitted = [failures[key] for key in sorted(current.intersection(failures))]
        if omitted:
            originals = [o for o in originals if o['economic_key'] not in failures]
            originals[0] = dict(originals[0], unchanged_failures=omitted)
    if run.get('markets'):
        from app.collection.market_capacity import group_blocker
        until = min(stamp(o['row']['calculation_until']) for o in originals)
        if reason := group_blocker(originals, min(5, (until-at).total_seconds()), capacity):
            return reason
    if reason := reserve(db, run, game, originals):
        return reason
    episode = uuid4()
    for original in originals:
        row = original['row']
        db.execute("""INSERT INTO public.availability_observation
            (run_id,selection_id,episode,venue,revision,original,change_reason,deadline,detected_at)
            VALUES (%s,%s,%s,%s,%s,%s,'main_first',%s,%s)""",
            (run['id'], hashed([row['venue'],row['bet_id']]),episode,row['venue'],row['revision'],
             Jsonb(original),stamp(row['calculation_until']),at))
    if run.get('markets'):
        db.execute("""UPDATE public.market_opportunity_revision SET status='checking'
            WHERE run_id=%s AND id=ANY(%s)""",
            (run['id'], [o['markets']['revision_id'] for o in originals]))
    db.execute("SELECT pg_notify('predict_availability','cohort')")
