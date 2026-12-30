"""One prospective paper decision per economic selection and venue."""
from fractions import Fraction

from app.comparison import main_first, main_risk
from app.comparison.source_clock import exchange_expiry
from . import paper_game
from .store import encoded, hashed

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
    # A verifier can finish the prior attempt after the publisher takes its
    # repeatable-read snapshot. Skip keys already in that snapshot so ON
    # CONFLICT need not inspect a newer row version and abort the whole batch.
    # The unique constraint still protects simultaneous first admissions.
    inserted = db.execute("""INSERT INTO public.verified_paper_attempt(observation_id,run_id,pick)
        SELECT %(observation)s,%(run)s,%(pick)s WHERE NOT EXISTS (
            SELECT 1 FROM public.verified_paper_attempt WHERE run_id=%(run)s AND pick=%(pick)s)
        ON CONFLICT (run_id,pick) DO NOTHING""", dict(observation=identity, run=run['id'], pick=pick))
    return None if inserted.rowcount else 'paper_duplicate'


def stop(db, run):
    # The caller has already locked the run. A late HTTP response cannot
    # turn a stopped attempt into a fill.
    db.execute("""UPDATE public.verified_paper_attempt
        SET status='abstained', reason='owner_stop', finished_at=clock_timestamp()
        WHERE run_id=%s AND status IN ('waiting','checking')""", (run,))


def maintain(db):
    """Resolve failed checks and orphaned claims without replaying a GET."""
    from .availability import WINDOW

    db.execute("""UPDATE public.verified_paper_attempt p SET
        status='abstained', finished_at=clock_timestamp(),
        reason=CASE WHEN p.status='checking' THEN 'execution_interrupted'
                    WHEN o.disposition='confirmed' THEN 'execution_expired'
                    ELSE COALESCE(o.result->>'reason',o.disposition) END
        FROM public.availability_observation o
        WHERE p.observation_id=o.id AND p.status IN ('waiting','checking')
          AND o.persisted_at IS NOT NULL AND (o.disposition<>'confirmed'
            OR LEAST(o.deadline, o.persisted_at+%s) <= statement_timestamp())""", (WINDOW,))


def claim(db, venue):
    """Read a committed verdict in a NEW transaction. Never use its book as a fill."""
    from .availability import WINDOW

    with db.transaction():
        return db.execute("""WITH first AS (
            SELECT p.observation_id FROM public.verified_paper_attempt p
            JOIN public.availability_observation o ON o.id=p.observation_id AND o.run_id=p.run_id
            JOIN public.availability_run r ON r.id=p.run_id
            WHERE p.status='waiting' AND o.venue=%s AND o.disposition='confirmed'
              AND r.stopped_at IS NULL AND r.settings->>'paper_policy'=ANY(%s)
              AND o.deadline>statement_timestamp() AND o.persisted_at+%s>statement_timestamp()
            ORDER BY o.persisted_at,o.id LIMIT 1 FOR UPDATE OF p SKIP LOCKED
        )
        UPDATE public.verified_paper_attempt p SET status='checking', claimed_at=clock_timestamp()
        FROM first f, public.availability_observation o
        WHERE p.observation_id=f.observation_id AND o.id=f.observation_id
        RETURNING o.id,o.run_id,o.venue,o.original,o.result,o.detected_at,o.committed_at AS observed_at,
            o.persisted_at AS committed_at,o.deadline,p.claimed_at,TRUE AS paper_execution""",
            (venue, [POLICY, main_first.POLICY], WINDOW)).fetchone()


def allowed(db, job, *, saving=False):
    from app.comparison import fee_mode
    from . import availability as ledger

    # Stop takes the run lock first too. Do not hold locks across either GET.
    lock = ' FOR SHARE OF r FOR UPDATE OF p' if saving else ''
    state = db.execute("""SELECT r.pressure,clock_timestamp() AS at FROM public.availability_run r
        JOIN public.verified_paper_attempt p ON r.id=p.run_id
        WHERE r.id=%s AND r.stopped_at IS NULL AND p.observation_id=%s
          AND p.status='checking' AND p.claimed_at=%s""" + lock,
        (job['run_id'], job['id'], job['claimed_at'])).fetchone()
    if not state:
        return 'stopped'
    if state['pressure']:
        return 'storage_pressure'
    if saving and job['original'].get('markets'):
        from app.collection.runtime_status import AUTHORITY_LOCK
        from .native_trading import PUBLICATION_LOCK
        # Never wait behind a publisher or a control change. Acquire these
        # only after the potentially blocking run/attempt locks above.
        if not db.execute("SELECT pg_try_advisory_xact_lock(%s) ok", (PUBLICATION_LOCK,)).fetchone()['ok']:
            return 'publication_busy'
        if not db.execute("SELECT pg_try_advisory_xact_lock_shared(%s) ok", (AUTHORITY_LOCK,)).fetchone()['ok']:
            return 'authority_busy'
        state['at'] = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
    at = state['at']
    if at >= job['deadline'] or at >= job['committed_at'] + ledger.WINDOW:
        return 'execution_expired'
    paused, pauses, sgo = ledger.health(db, at)
    for source in (job['venue'], 'sportsgameodds'):
        if source in paused or pauses.get(source, job['detected_at']) > job['detected_at']:
            return 'source_paused'
    if (ledger.rejected(sgo, job['original']) or sgo['interrupted']
            or sgo['through'] and sgo['through'] > job['detected_at']):
        return 'reference_interrupted'
    mode = fee_mode.read(db)
    if not mode['enabled'] or mode['revision'] != job['original']['fee_mode']['revision']:
        return 'fee_mode_changed'
    if job['original'].get('paper_policy') == main_first.POLICY:
        if job['original'].get('markets'):
            from .market_opportunities import current
            return current(db, job, at, execution=True, mode=mode)
        from .main_sampler import can_execute
        return can_execute(db, job['original'], at)
    return None


def decision_book(job):
    """Only the independently saved combined decision may authorize the read."""
    from .availability import WINDOW
    from .availability_checks import leg_clocks

    result = job['result']
    original = job['original']
    trigger, saved = job['observed_at'], job['committed_at']
    if (original.get('verification') != 'combined' or not result.get('timely')
            or result['disposition'] != 'confirmed' or not trigger < saved <= trigger + WINDOW
            or (not original.get('markets') and original['row']['liquidity']['size_status'] != 'full_size')):
        return None
    exchange, sports = result['exchange'], result['sportsbook']
    if (exchange['disposition'] != 'confirmed' or sports['status'] != 'confirmed'
            or not exchange['timely'] or not sports['timely']
            or not result['reference'] or sports['reference'] != result['reference']
            or not leg_clocks(exchange, sports, trigger, saved)):
        return None
    if original.get('paper_policy') == main_first.POLICY:
        if (result.get('decision', {}).get('winner') != original['row']['id']
                or not main_risk.valid_terms(dict(result['liquidity'],
                    paper_rules=original.get('markets', {}).get('rules')))):
            return None
    return exchange['book']


def finish(db, job, result, requests):
    """Persist the first outcome only. Test wall time after locks and pricing."""
    from psycopg.types.json import Jsonb
    from .availability import WINDOW
    from .store import stamp

    with db.transaction():
        blocked = allowed(db, job, saving=True)
        main = job['original'].get('paper_policy') == main_first.POLICY
        rules = job['original'].get('markets', {}).get('rules')
        if main:
            if rules is not None and result.get('liquidity'):
                # Standalone grade and closing-price readers receive the execution only.
                result = dict(result, liquidity=dict(result['liquidity'], paper_rules=rules))
            from .main_measurements import EXECUTION_LIMIT
            if len(encoded(dict(result, requests=requests))) > EXECUTION_LIMIT:
                from .availability_checks import compact_requests

                result = dict(disposition='inconclusive',reason='execution_capacity')
                requests = compact_requests(requests) if job['original'].get('markets') else []
            if not blocked and result['disposition'] == 'confirmed' and (
                    not main_risk.valid_terms(result['liquidity'])
                    or result['reference'] != job['result']['reference'] or not decision_book(job)):
                blocked = 'execution_terms_invalid'
        evidence = Jsonb(dict(result, requests=requests))
        if blocked == 'stopped':
            # Preserve transport evidence if Stop or expiry won the race.
            db.execute("""UPDATE public.verified_paper_attempt SET execution=%s
                WHERE observation_id=%s AND status='abstained' AND execution IS NULL AND claimed_at=%s""",
                (evidence, job['id'], job['claimed_at']))
            return
        cutoff = min(job['deadline'], job['committed_at'] + WINDOW, stamp(job['original']['row']['kickoff']))
        if job['original'].get('markets'):
            cutoff = min(cutoff, stamp(job['result']['decision']['valid_until']))
        status, reason = 'abstained', blocked or result['reason']
        if not blocked and result['disposition'] == 'confirmed':
            book = result['book']
            expiry = stamp(book['valid_until'])
            cutoff = min(cutoff, exchange_expiry(book, expiry) if main else expiry)
            status, reason = 'filled', 'filled'
        elif not blocked and result['disposition'] in ('price_moved','insufficient_depth','edge_below_threshold'):
            status = 'unfilled'

        def persist(state, cause):
            return db.execute("""WITH sample AS MATERIALIZED (SELECT clock_timestamp() AS at, %s::timestamptz AS cutoff)
            UPDATE public.verified_paper_attempt SET execution=%s, finished_at=s.at,
                status=CASE WHEN s.at>=s.cutoff THEN 'abstained' ELSE %s END,
                reason=CASE WHEN s.at>=s.cutoff THEN 'execution_expired' ELSE %s END
            FROM sample s WHERE observation_id=%s AND status='checking' RETURNING status""",
                (cutoff, evidence, state, cause, job['id'])).fetchone()

        if rules is not None and status == 'filled':
            paper_game.try_fill(db, job, persist)
        else:
            persist(status, reason)
