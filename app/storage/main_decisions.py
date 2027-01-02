"""Freeze a single cross-venue cohort and join its checks before execution."""
from datetime import datetime
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.comparison import main_first, paper_rules
from . import paper_game
from app.comparison.source_clock import exchange_expiry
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


def _known_alternate(member):
    original = member['original']
    prior = original['classification']
    if prior['role'] != 'alternate':
        return False
    if not original.get('markets'):
        return True
    # A book may move its main line between discovery and verification.
    # A missing exchange result is harmless only when the independent
    # sportsbook evidence still establishes the lower-ranked role.
    sports = (member['result'] or {}).get('sportsbook') or {}
    current = sports.get('classification') or {}
    return (sports.get('status') == 'confirmed' and sports.get('timely') is True
            and all(k in current and current[k] == prior[k] for k in ('role', 'anchor', 'strike')))


def comparison(rows):
    candidates = [_candidate(o) for o in rows]
    marker = rows[0]['original'].get('markets', {})
    rules = marker.get('rules')
    priority = rules['priority'] if rules else 'main_first'
    winner, reason = main_first.choose(candidates, threshold=paper_rules.minimum_ev(rules), priority=priority)
    # Missing checks are not negative economic evidence. Only a known
    # alternate can never displace an independently confirmed main.
    for candidate, o in zip(candidates, rows, strict=True):
        if o['disposition'] in ('confirmed','price_moved','insufficient_depth','edge_below_threshold'):
            continue
        known = _known_alternate(o)
        if o['original'].get('markets') and candidate['role'] == 'alternate':
            # An interrupted verifier may append its receipt after selection.
            candidate['alternate_confirmed'] = known
        if priority == 'main_first' and winner and winner['role'] == 'main' and known:
            continue
        winner, reason = None, 'comparison_incomplete'
        break
    if any((o['original'].get('markets', {}).get('rule_id'), o['original'].get('markets', {}).get('rules'))
           != (marker.get('rule_id'), rules) for o in rows):
        winner, reason = None, 'rule_changed'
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
            WHERE o.run_id=%s AND NOT o.cohort_complete GROUP BY o.episode
            HAVING count(p.observation_id)=0 AND bool_and(o.persisted_at IS NOT NULL)
            ORDER BY min(o.id)""", (run['id'],)).fetchall()
        for item in ready:
            rows = db.execute("""SELECT id,original,result,disposition,venue,deadline,persisted_at FROM public.availability_observation
                WHERE run_id=%s AND episode=%s AND NOT cohort_complete ORDER BY id FOR UPDATE""",
                (run['id'], item['episode'])).fetchall()
            decision = comparison(rows)
            selected = next((o for o in rows if o['original']['row']['id'] == decision['winner']), rows[0])
            game = selected['original']['row']['canonical_game_id']
            if decision['winner'] and selected['original'].get('markets'):
                from .availability import WINDOW
                # The first response can expire while another reader is still working.
                # Only an alternate is unable to displace a verified main.
                rules = selected['original']['markets'].get('rules')
                main = (selected['original']['classification']['role'] == 'main'
                        and (not rules or rules['priority'] == 'main_first'))
                until = selected['persisted_at'] + WINDOW
                for peer in rows:
                    if main and peer['original']['classification']['role'] == 'alternate':
                        continue
                    book = peer['result']['exchange']['book']
                    until = min(until, peer['deadline'], exchange_expiry(book, stamp(book['valid_until'])))
                decision['valid_until'] = until.isoformat()
                if db.execute("SELECT clock_timestamp() >= %s expired", (until,)).fetchone()['expired']:
                    decision.update(winner=None, reason='comparison_expired')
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
            # Keep resolved members out of the worker's active index. This
            # update and the choice above commit or roll back together. Late
            # receipts still use their own independent reservation predicate.
            db.execute('''UPDATE public.availability_observation SET cohort_complete=true
                WHERE id=ANY(%s)''', ([o['id'] for o in rows],))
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
    from app.collection.release_drain import admitting
    if not admitting(db):
        return 'release_drain'
    if originals[0].get('markets', {}).get('rules') and paper_game.purchased(db, originals):
        return 'already_filled'
    # An automatic continuation is still the same owner decision. A new
    # publication of identical terms cannot buy another pair of checks.
    # Stop followed by manual Enable has no parent and remains independent.
    previous = db.execute("""WITH RECURSIVE periods AS (
            SELECT id, (settings->>'continued_from')::uuid AS parent FROM public.availability_run WHERE id=%s
            UNION SELECT r.id, (r.settings->>'continued_from')::uuid FROM public.availability_run r
                JOIN periods p ON r.id=p.parent
        ) SELECT o.id,o.episode,o.original->>'economic_key' economic_key,
            o.original#>'{markets,purchase_range}' AS purchase_range,
            o.disposition,o.result#>>'{decision,winner}' AS winner,p.status,p.finished_at
        FROM public.availability_observation o
        LEFT JOIN public.verified_paper_attempt p ON p.observation_id=o.id
        WHERE o.run_id=ANY(ARRAY(SELECT id FROM periods)) AND o.original->>'paper_policy'='main-first-v1'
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
        # The reviewer can check a previously weak offer once when it
        # first qualifies (for example, the ask gains sufficient depth).
        # Consult the whole run so cycling settings cannot reset that gate.
        current = {o['economic_key'] for o in originals}
        if not current.difference(o['economic_key'] for o in previous):
            qualified = {o['economic_key'] for o in originals if run.get('rules') and o['markets']['purchase_range']}
            if not qualified.difference(o['economic_key'] for o in previous if o['purchase_range'] is True):
                return 'comparison_unchanged'
        failures = {o['economic_key']: str(o['id']) for o in previous
                    if o['disposition'] != 'confirmed' or o['winner']}
        omitted = [failures[key] for key in sorted(current.intersection(failures))]
        # A changed Markets comparison needs fresh proof for every potential
        # winner. Suppress a wholly unchanged cohort above, never drop a
        # previously inconclusive main from a new comparison.
        if omitted and not run.get('markets'):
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
    admissions = []
    for original in originals:
        row = original['row']
        admission = db.execute("""INSERT INTO public.availability_observation
            (run_id,selection_id,episode,venue,revision,original,change_reason,deadline,detected_at)
            VALUES (%s,%s,%s,%s,%s,%s,'main_first',%s,%s) RETURNING id""",
            (run['id'], hashed([row['venue'],row['bet_id']]),episode,row['venue'],row['revision'],
             Jsonb(original),stamp(row['calculation_until']),at)).fetchone()
        admissions.append(admission['id'])
    if run.get('rules'):
        db.execute("""UPDATE public.market_opportunity_revision m SET status='checking',
                evidence_id=coalesce(m.evidence_id, a.first_id)
            FROM unnest(%s::bigint[],%s::bigint[]) a(revision,first_id)
            WHERE m.run_id=%s AND m.id=a.revision""",
            ([o['markets']['revision_id'] for o in originals], admissions,run['id']))
    elif run.get('markets'):
        db.execute("""UPDATE public.market_opportunity_revision SET status='checking'
            WHERE run_id=%s AND id=ANY(%s)""",
            (run['id'], [o['markets']['revision_id'] for o in originals]))
    db.execute("SELECT pg_notify('predict_availability','cohort')")
