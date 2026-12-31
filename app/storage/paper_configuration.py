"""Prospective reviewer settings. The publication fence orders edits with committed inputs."""
from psycopg.types.json import Jsonb

from app.collection.native_trading_identity import expected
from app.comparison import main_risk, paper_rules
from app.research.workspace import SelectionError
from . import market_delivery, native_trading
from .store import stamp


def installed(db):
    return db.execute("SELECT to_regclass('public.paper_rule') IS NOT NULL AS ok").fetchone()['ok']


def latest(db):
    if not installed(db):
        raise SelectionError('Paper Trading needs migration 172 before editing or starting.')
    row = db.execute("SELECT id::text, rules FROM public.paper_rule ORDER BY id::bigint DESC LIMIT 1").fetchone()
    return (row['id'], row['rules']) if row else ('0', paper_rules.DEFAULTS)


def history(db):
    entries = [dict(id='0', prior_id=None, effective_at=None, rules=paper_rules.DEFAULTS)]
    for row in db.execute("""SELECT id::text, prior_id::text, effective_at, rules
            FROM public.paper_rule ORDER BY id::bigint"""):
        entries.append(dict(row, effective_at=row['effective_at'].isoformat()))
    return entries


def _eligible(original, rules, at):
    if (not original['fee_mode']['enabled'] or paper_rules.screen(original, rules, at)
            or original['markets'].get('local', 'consistent') != 'consistent'):
        return False
    depth = main_risk.evaluate(dict(original['book'], valid_until=original['row']['kickoff']),
                               at=at, expected=expected(original['record']),
                               probability=original['reference']['probability'], rules=rules)
    return depth['qualifies']


def _apply(db, run, version, rules):
    from app.collection.runtime_status import AUTHORITY_LOCK
    active = run and not run['stopped_at'] and run['policy'] == 'markets-2'
    if active:
        db.execute('SELECT pg_advisory_xact_lock_shared(%s)', (AUTHORITY_LOCK,))
        rid = run['id']
        if (run['pressure'] or market_delivery.blocked(db, rid) or market_delivery.pending(db, rid)
                or db.execute("""SELECT 1 FROM public.availability_observation o
                    LEFT JOIN public.verified_paper_attempt p ON p.observation_id=o.id
                    WHERE o.run_id=%s GROUP BY o.episode
                    HAVING count(p.observation_id)=0 OR bool_or(o.disposition IN ('pending','checking')
                    OR p.status IN ('waiting','checking')) LIMIT 1""", (rid,)).fetchone()):
            raise SelectionError('Checks or delivery remain outstanding. Wait for completion or Stop before applying.')
    saved = db.execute("""INSERT INTO public.paper_rule(prior_id,rules)
        VALUES (%s,%s) RETURNING id::text,effective_at""", (None if version=='0' else version, Jsonb(rules))).fetchone()
    try:
        if active:
            # This update also aborts an obsolete repeatable-read consumer.
            db.execute('UPDATE public.availability_run SET current_rule_id=%s WHERE id=%s', (saved['id'],rid))
            market_delivery._snapshot(db, rid, saved['effective_at'], 'rules', None)
        market_delivery._check_budget(db)
    except market_delivery.DeliveryFault as error:
        raise SelectionError('Insufficient reviewer capacity. Rules have not changed.') from error
    return saved['id']


def current(db, *, lock=False):
    # Prefer the unique open owner even if an older import has a later clock.
    return db.execute("""SELECT id::text, stopped_at, worker_at, pressure,
            settings->>'version' AS policy, settings->>'paper_policy' AS paper_policy
        FROM public.availability_run ORDER BY stopped_at DESC NULLS FIRST, started_at DESC, id DESC LIMIT 1"""
        + (' FOR UPDATE' if lock else '')).fetchone()


def change(db, action, expected_run, rule_id, draft):
    try:
        rules = paper_rules.validate(draft)
    except ValueError as error:
        raise SelectionError(str(error)) from error
    apply = action == 'apply_rules'
    with db.transaction():
        if apply:
            db.execute('SELECT pg_advisory_xact_lock(%s)', (native_trading.PUBLICATION_LOCK,))
        run = current(db, lock=apply)
        version, previous = latest(db)
        if (run and run['id']) != expected_run or version != rule_id:
            raise SelectionError('Paper Trading changed. Refresh before editing.')
        changes = {k:[previous[k], v] for k,v in rules.items() if v != previous[k]}
        before = after = evaluated = 0
        if apply:
            if not changes:
                raise SelectionError('These rules are already current.')
            version = _apply(db, run, version, rules)
        elif run:
            with db.cursor(name='paper_preview') as cur:
                cur.execute("""SELECT e.evidence AS original, e.observed_at
                    FROM public.paper_revision_evidence e JOIN public.availability_run r ON r.id=e.run_id
                    WHERE r.settings->>'version'='markets-2' ORDER BY e.id DESC LIMIT 500""")
                for row in cur:
                    original, at = row['original'], stamp(row['observed_at'])
                    before += _eligible(original, previous, at)
                    after += _eligible(original, rules, at)
                    evaluated += 1
        return dict(rule_id=version, rules=rules, changes=changes, before=before, after=after, evaluated=evaluated)
