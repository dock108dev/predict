"""Bounded sample windows and cross-run admission for main-first paper only."""
from collections import Counter
from datetime import timedelta
from fractions import Fraction
import json
import zlib

from app.collection import current_storage_policy as storage
from app.collection.odds_http import BudgetStop
from app.comparison.main_first import POLICY
from .store import encoded, stamp

KIB = 1024
BUDGET = 128 * storage.MIB
WINDOW_POOL = 32 * storage.MIB
ORIGINAL_LIMIT = 128 * KIB
RESULT_LIMIT = 128 * KIB
EXECUTION_LIMIT = 64 * KIB
CLOSE_LIMIT = 8 * KIB
# Keep ordinary summaries inline on a PostgreSQL page. Toasting a large
# value on every sampled update amplified transient writes in slate replay.
WINDOW_LIMIT = 1536
LINE_LIMIT = 6
PURCHASE_VERSION = 'eligible-roles-v2'
ATTEMPT_LIMIT = 4
CONTENDER_LIMIT = 16
# Start in minutes to kickoff, sample spacing in seconds. Never poll a provider.
PHASES = {'early': (1440, 300), 'main': (60, 30), 'both': (30, 30), 'closing': (5, 60)}


def _phase(seconds):
    return next((p for p in reversed(PHASES) if 0 < seconds <= 60 * PHASES[p][0]), None)


def _windows(db):
    return db.execute("""SELECT pg_total_relation_size('public.main_paper_window') AS n""").fetchone()['n']


def _charge(db):
    # A terminal interrupted check can still receive a late response. Keep
    # the allowance for that leg. A confirmed comparison without its execution
    # still needs its full allowance until this cohort has made its choice.
    usage = db.execute("""WITH committed AS (
        SELECT o.run_id,o.episode,o.disposition,o.persisted_at,
            p.status='filled' AND g.closing_frames IS NULL AS closing_due,
            pg_column_size(o.original)+coalesce(pg_column_size(o.result),0)
            +coalesce(pg_column_size(p.execution),0)+coalesce(pg_column_size(p.grade),0) AS bytes,
            (o.disposition IN ('interrupted','stopped','late','inconclusive') AND
                NOT coalesce(o.result ?& array['exchange','sportsbook'],false)) AS late,
            p.status IN ('waiting', 'checking') OR
                (p.claimed_at IS NOT NULL AND p.execution IS NULL) AS unfinished,
            bool_or(p.observation_id IS NOT NULL) OVER (PARTITION BY o.run_id,o.episode) AS chosen
        FROM public.availability_run r JOIN public.availability_observation o ON r.id=o.run_id
        LEFT JOIN public.verified_paper_attempt p ON p.observation_id=o.id
        LEFT JOIN public.main_paper_game g ON g.run_id=p.run_id AND g.game=p.main_game
        WHERE r.settings->>'paper_policy'=%s
    ) SELECT coalesce(sum(bytes+4096),0) AS retained,
        count(*) FILTER(WHERE closing_due) AS closes,
        count(*) FILTER(WHERE persisted_at IS NULL OR late) AS checks,
        count(*) FILTER(WHERE persisted_at IS NULL OR unfinished
            OR (disposition='confirmed' AND NOT chosen)) AS executions
        FROM committed""", (POLICY,)).fetchone()
    growth = db.execute("""SELECT pg_total_relation_size('public.availability_observation')
        + pg_total_relation_size('public.verified_paper_attempt')
        + pg_total_relation_size('public.availability_gap') - initial_bytes AS shared,
        pg_total_relation_size('public.main_paper_game')+pg_total_relation_size('public.main_paper_budget')
        AS dedicated FROM public.main_paper_budget""").fetchone()
    # Reused pages must not make retained rows free. Conversely a pinned
    # snapshot can delay page reuse, so charge larger physical growth too.
    return (growth['dedicated'] + max(growth['shared'], int(usage['retained']))
            + usage['closes'] * 3 * CLOSE_LIMIT + usage['checks'] * 3 * RESULT_LIMIT + usage['executions'] * 2 * EXECUTION_LIMIT)


def _runway(db, size, *, optional):
    try:
        # Leave additional room for ordinary state and pending grades, and
        # disable optional measurements first. Keep the shared guard intact.
        floor = (192 if optional else 96) * storage.MIB
        storage.require_sql_runway(db, size + floor // 3)
    except (BudgetStop, ValueError, OSError):
        return False
    return True


def reserve(db, run, game, originals):
    """Must share the transaction that inserts every member, or none."""
    if not originals or len(originals) > CONTENDER_LIMIT:
        return 'comparison_capacity'
    sizes = [len(encoded(item)) for item in originals]
    if max(sizes) > ORIGINAL_LIMIT:
        return 'evidence_too_large'
    needed = sum(3 * (size + RESULT_LIMIT) + 2 * EXECUTION_LIMIT + 3 * CLOSE_LIMIT + 32 * KIB for size in sizes)
    if run.get('pressure') or not _runway(db, needed, optional=False):
        return 'storage_pressure'
    # Serialize across games even on repeatable-read snapshots. A stale
    # concurrent admission loses to a serialization failure before enrolling.
    db.execute('SELECT generation FROM public.main_paper_budget WHERE singleton FOR UPDATE')
    if db.execute('''SELECT 1 FROM public.main_paper_game
            WHERE run_id=%s AND game=%s AND attempts>=%s''', (run['id'],game,ATTEMPT_LIMIT)).fetchone():
        return 'attempt_capacity'
    if _charge(db) + needed > BUDGET - WINDOW_POOL:
        return 'decision_capacity'
    db.execute('UPDATE public.main_paper_budget SET generation=generation+1 WHERE singleton')
    saved = db.execute("""INSERT INTO public.main_paper_game AS g(run_id,game,attempts)
        VALUES (%s,%s,1) ON CONFLICT(run_id,game) DO UPDATE SET attempts=g.attempts+1
        WHERE g.attempts<%s""", (run['id'], game, ATTEMPT_LIMIT))
    return None if saved.rowcount else 'attempt_capacity'


def _count(counts, key, value=1):
    if key not in counts and len(counts) >= 24:
        key = 'other'
    counts[key] = counts.get(key, 0) + value


def _range(dest, key, value):
    if value is None:
        return
    number = Fraction(str(value))
    if key not in dest:
        dest[key] = [str(number), str(number)]
    else:
        lo, hi = dest[key]
        dest[key] = [str(min(Fraction(lo), number)), str(max(Fraction(hi), number))]


def _line(line, sample, now, previous, continuous):
    fields = ('price','probability','ev','liquidity','anchor','role','age','reason','revision')
    point = {k: str(sample[k]) if sample.get(k) is not None else None for k in fields}
    point['at'] = now
    covered = sample.get('covered', True)
    point['covered'] = covered
    if not line:
        line.update({k: sample.get(k) for k in ('id','venue','family','period','side','line')},
                    open=point, observations=0, episodes=0, observed_seconds=0,
                    price_changes=0, anchor_changes=0, reasons={}, ranges={})
    before = line.get('last')
    line['last'] = point
    line['observations'] += 1
    if point['reason']:
        _count(line['reasons'], point['reason'])
    if not covered:
        return
    adjacent = continuous and before and before['at'] == previous and before['covered']
    for key in ('price','anchor'):
        if adjacent and None not in (before[key],point[key]) and before[key] != point[key]:
            line[key + '_changes'] += 1
    for key in ('price','probability','ev','liquidity','age'):
        _range(line['ranges'], key, point[key])
    if not point['reason']:
        line.setdefault('first_qualified_at', now)
        line['last_qualified_at'] = now
        if not adjacent or before['reason']:
            line['episodes'] += 1
        elif before['revision'] and before['revision'] == point['revision']:
            line['observed_seconds'] += (stamp(now)-stamp(previous)) // timedelta(seconds=1)


def _purchase_counts(window, samples, phase, now):
    """Keep the policy denominator independent of retained per-line detail."""
    if 'purchase' not in window:
        window['measurement_version'] = PURCHASE_VERSION
        window['purchase'] = dict(since=now, seen=0, evaluated=0, stale=0, qualified=0,
                                  rejected=0, waiting=0, unclassified=0, reference=0)
    counts = window['purchase']
    included = []
    unresolved = False
    for sample in samples:
        if sample.get('reason') in ('inactive', 'stream_interrupted', 'occurrence_changed'):
            _count(counts, sample['reason'])
            unresolved |= sample['reason'] != 'inactive'
            continue
        role = sample.get('role')
        if role not in ('main', 'alternate'):
            # Reference lookup precedes classification. An absent exact pair
            # explains an unknown role, never an eligible rejection.
            cause = sample.get('reason') or 'classification_missing'
            _count(counts.setdefault('unclassified_reasons', {}), cause)
            _count(window['reasons'], cause)
            counts['unclassified'] += 1
            unresolved = True
            continue
        if phase == 'main' and role == 'alternate':
            counts['waiting'] += 1
            continue
        included.append(sample)
        counts['seen'] += 1
        reason = sample.get('reason')
        if sample.get('covered', True):
            counts['evaluated'] += 1
            counts['rejected' if reason else 'qualified'] += 1
        elif reason == 'stale':
            counts['stale'] += 1
        elif (reason or '').startswith('reference_'):
            counts['reference'] += 1
    return included, unresolved


def _summary(window, samples, phase, kickoff, at, *, gap):
    now = at.isoformat()
    purchase = phase in ('main', 'both')
    earlier = None
    if purchase and window and not _current(window):
        # Preserve the complete earlier interval, including omitted-detail
        # counts and the last sample clock. Never seed a new peak from it.
        earlier = window.copy()
        window.clear()
    if not window:
        start = kickoff - timedelta(minutes=PHASES[phase][0])
        window.update(first_at=now, kickoff=kickoff.isoformat(), late_seconds=(at-start)//timedelta(seconds=1),
                      samples=0, covered_samples=0, gaps=0, candidates=0, reasons={}, lines=[],
                      max_qualifying=None, omitted=0, episodes=0, eligible=False)
    if earlier:
        window['earlier_window'] = earlier
        window['earlier_screening'] = earlier.get('purchase') or _screening(earlier)
    if samples:
        window['name'] = samples[0].get('name')
    unresolved = False
    if phase in ('main','both'):
        samples, unresolved = _purchase_counts(window, samples, phase, now)
    previous = window.get('last_at')
    window.update(last_at=now, samples=window['samples']+1)
    candidates = [s for s in samples if s.get('covered', True)]
    qualifying = sum(not s.get('reason') for s in candidates)
    if unresolved or not samples or len(candidates) != len(samples) or gap:
        window['gaps'] += 1
    if candidates:
        window['covered_samples'] += 1
        window['candidates'] += len(candidates)
        if phase in ('main','both'):
            window['eligible'] = True
            if qualifying or not (unresolved or gap) and len(candidates) == len(samples):
                window['max_qualifying'] = max(window['max_qualifying'] or 0, qualifying)
    if purchase and window['gaps'] and window['max_qualifying'] == 0:
        window['max_qualifying'] = None
    if qualifying:
        window.setdefault('first_qualified_at', now)
        window['last_qualified_at'] = now
        if gap or not window.get('last_qualifying'):
            window['episodes'] += 1
    window['last_qualifying'] = qualifying if candidates else None
    lines = {(s['id'], s['venue'], s['family'], s['period'], s['side'], s['line']): s for s in window['lines']}
    for sample in sorted(samples, key=lambda s: (
            bool(s.get('reason')), s.get('role') != 'main', str(s.get('id')))):
        if sample.get('reason'):
            _count(window['reasons'], sample['reason'])
        key = tuple(sample.get(k) for k in ('id','venue','family','period','side','line'))
        if key not in lines and len(lines) >= LINE_LIMIT:
            window['omitted'] += 1
            continue
        _line(lines.setdefault(key, {}), sample, now, previous, not gap)
    window['lines'] = list(lines.values())
    return window


def _current(window):
    return 'purchase' in window and window.get('measurement_version') == PURCHASE_VERSION


def _unpack(payload):
    return json.loads(zlib.decompress(payload))


def _pack(window):
    """Preserve each interval's totals and charge omitted detail to its owner."""
    packed = zlib.compress(encoded(window), 1)
    earlier = window.get('earlier_window')
    if earlier and len(packed) > WINDOW_LIMIT:
        packed = zlib.compress(encoded(window), 9)
    for interval in (window, earlier):
        while len(packed) > WINDOW_LIMIT and interval and interval['lines']:
            interval['omitted'] += interval['lines'].pop()['observations']
            packed = zlib.compress(encoded(window), 9 if earlier else 1)
    return packed


def observe(db, run, game, kickoff, at, samples, *, exclusion=None, writes=None):
    """One ordinary snapshot. No durable scratch rows or replay of missed ticks."""
    phase = _phase((kickoff-at).total_seconds())
    if not phase:
        return None
    prior = db.execute("""SELECT measured_at,kickoff,summary FROM public.main_paper_window
        WHERE run_id=%s AND game=%s AND phase=%s""", (run['id'],game,phase)).fetchone()
    interval = timedelta(seconds=PHASES[phase][1])
    if prior and at <= prior['measured_at']:
        return None
    if prior and kickoff != prior['kickoff']:
        return 'measurement_start_changed'
    window = _unpack(prior['summary']) if prior else {}
    first_refusal = exclusion and exclusion not in window.get('reasons', {})
    upgrading = phase in ('main', 'both') and not _current(window)
    if prior and not upgrading and at-prior['measured_at'] < interval and not first_refusal:
        # Keep the first qualifying observation and first actual choice too.
        peak = window['max_qualifying'] or 0
        if peak >= 2 or sum(not s.get('reason') and s.get('covered',True) for s in samples) <= peak:
            return None
    if (run.get('pressure') or _windows(db) + 64 * KIB > WINDOW_POOL
            or not _runway(db, 64 * KIB, optional=True)):
        return 'measurement_capacity'
    gap = bool((prior and at-prior['measured_at'] > interval * 2) or db.execute(
        """SELECT 1 FROM public.availability_gap WHERE run_id=%s
        AND started_at<=%s AND (ended_at IS NULL OR ended_at>%s) LIMIT 1""",
        (run['id'],at,prior['measured_at'] if prior else at)).fetchone())
    _summary(window, samples, phase, kickoff, at, gap=gap)
    if exclusion:
        _count(window['reasons'], exclusion)
    packed = _pack(window)
    if len(packed) > WINDOW_LIMIT:
        return 'measurement_capacity'
    db.execute("""INSERT INTO public.main_paper_window AS w(run_id,game,phase,kickoff,measured_at,summary)
        VALUES (%s,%s,%s,%s,%s,%s)
        ON CONFLICT(run_id,game,phase) DO UPDATE SET measured_at=excluded.measured_at, summary=excluded.summary
        WHERE w.measured_at<excluded.measured_at AND w.kickoff=excluded.kickoff""",
        (run['id'],game,phase,kickoff,at,packed))
    if writes is not None:
        writes.add(game)
    return None


def _screening(window):
    """Reconstruct saved offer counts without rewriting compressed history.

    Reasons include group-level refusals. Count actual samples including
    omitted detail, never sum every reason as if each were a distinct offer.
    """
    seen = window['omitted'] + sum(line['observations'] for line in window['lines'])
    evaluated = window['candidates']
    reasons = window['reasons']
    rejected = sum(reasons.get(key, 0) for key in (
        'insufficient_displayed_size', 'effective_odds_out_of_range', 'edge_below_threshold',
        'confirmed_empty', 'alternate_not_open', 'main_not_open', 'purchase_closed'))
    # Once the bounded reason map overflowed, omitted causes are unknowable.
    known = 'other' not in reasons
    return dict(seen=seen, evaluated=evaluated, rejected=rejected if known else None,
                qualified=evaluated-rejected if known else None,
                stale=reasons.get('stale', 0 if known else None))


def report(db, run, *, game=None):
    rid = run['id'] if isinstance(run, dict) else run
    games = {}
    for row in db.execute("""SELECT w.game,w.phase,w.summary,coalesce(g.attempts,0) attempts
            FROM public.main_paper_window w LEFT JOIN public.main_paper_game g USING (run_id,game)
            WHERE w.run_id=%s ORDER BY w.kickoff,w.game,w.measured_at""", (rid,)):
        window = _unpack(row['summary'])
        if row['phase'] in ('main','both'):
            if _current(window):
                window['screening'] = window.pop('purchase')
            else:
                window['measurement_version'] = 'legacy'
                window['earlier_screening'] = window.pop('purchase', None) or _screening(window)
        if game not in ('*',row['game']):
            window.pop('lines')
            window.get('earlier_window', {}).pop('lines', None)
        item = games.setdefault(row['game'], dict(game=row['game'], name=window.get('name'),
            kickoff=window['kickoff'], first_at=window['first_at'], last_at=window['last_at'],
            samples=0, eligible=False, max_qualifying=None, gaps=0, reasons=Counter(),
            windows={}, attempts=row['attempts']))
        item['windows'][row['phase']] = window
        item['last_at'] = window['last_at']
        item['samples'] += window['samples']
        item['gaps'] += window['gaps']
        item['reasons'].update(window['reasons'])
    for item in games.values():
        purchase = [w for phase, w in item['windows'].items() if phase in ('main', 'both')]
        current = [w for w in purchase if w.get('measurement_version') == PURCHASE_VERSION]
        # A prior phase cannot establish eligibility for a new definition.
        counted = current or purchase
        item['eligible'] = any(w['eligible'] for w in counted)
        item['purchase_gaps'] = sum(w['gaps'] for w in counted)
        item['max_qualifying'] = max((w['max_qualifying'] for w in counted
                                      if w['max_qualifying'] is not None), default=None)
        if item['purchase_gaps'] and item['max_qualifying'] == 0:
            item['max_qualifying'] = None
    # A frozen cohort still counts when pressure shed optional measurements.
    for row in db.execute("""SELECT g.game,g.attempts,o.episode,count(*) AS members,
            min(o.detected_at) AS sampled,min(o.original#>>'{row,game}') AS name,
            min(least((o.original#>>'{game_link,native_start}')::timestamptz,
                      (o.original#>>'{game_link,sgo_start}')::timestamptz,
                      (o.original#>>'{row,kickoff}')::timestamptz)) AS kickoff
        FROM public.main_paper_game g JOIN public.availability_observation o
            ON o.run_id=g.run_id AND o.original#>>'{row,canonical_game_id}'=g.game
        WHERE g.run_id=%s AND o.original->>'paper_policy'='main-first-v1'
        GROUP BY g.game,g.attempts,o.episode ORDER BY sampled""", (rid,)):
        at = row['sampled'].isoformat()
        item = games.setdefault(row['game'], dict(game=row['game'], name=row['name'],
            kickoff=row['kickoff'].isoformat() if row['kickoff'] else None, first_at=at, last_at=at, samples=0, eligible=True,
            max_qualifying=None, gaps=0, reasons=Counter(), windows={}, attempts=row['attempts']))
        item['eligible'] = True
        item['max_qualifying'] = max(item['max_qualifying'] or 0, row['members'])
        item['first_at'] = min(item['first_at'],at)
        item['last_at'] = max(item['last_at'],at)
        phase = _phase((stamp(row['kickoff'])-row['sampled']).total_seconds()) if row['kickoff'] else None
        if phase not in item['windows']:
            item['gaps'] += 1
            item['reasons']['measurement_missing'] += 1
            item['purchase_gaps'] = item.get('purchase_gaps', 0) + 1
    for item in games.values():
        item['sampled_purchase'] = bool(item['attempts'] or {'main','both'}.intersection(item['windows']))
        item['peak_incomplete'] = bool(item.get('purchase_gaps'))
    versions = {w['measurement_version'] for item in games.values()
                for w in item['windows'].values() if 'measurement_version' in w}
    if any('earlier_window' in w for item in games.values() for w in item['windows'].values()):
        versions.add('legacy')
    peaks = [item['max_qualifying'] for item in games.values() if item['sampled_purchase']]
    return dict(games=list(games.values()), sampled=len(peaks), measurement_versions=sorted(versions),
                incomplete_positive=sum(bool(g['max_qualifying']) and g['peak_incomplete'] for g in games.values()),
                observed=len(games), eligible=sum(g['eligible'] for g in games.values()),
                outside=len(games)-len(peaks), unknown=peaks.count(None), zero=peaks.count(0), one=peaks.count(1), multiple=sum((p or 0)>1 for p in peaks),
                budget_bytes=BUDGET, used_bytes=_charge(db)+_windows(db))


def retain_close(db, *, at=None):
    """Seal a normalized exact-line sequence once on the existing grading turn.

    No provider traffic or raw archive scan. Stopped fills remain eligible for
    offline evidence just as for corrections. Empty sentinel means no retained
    proof, so the ordinary read-only reconstruction may still recover it.
    """
    from app.research import closing_receipts
    from .store import hashed

    with db.transaction():
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        at = at or db.execute('SELECT statement_timestamp() AS at').fetchone()['at']
        due = db.execute("""SELECT p.run_id,p.main_game,p.observation_id,g.close_retries
            FROM public.verified_paper_attempt p
            JOIN public.main_paper_game g ON g.run_id=p.run_id AND g.game=p.main_game
            JOIN public.availability_observation o ON o.id=p.observation_id
            WHERE p.status='filled' AND p.game_id IS NOT NULL AND g.closing_frames IS NULL
              AND (g.retry_after IS NULL OR g.retry_after<=%s)
              AND least((o.original#>>'{game_link,native_start}')::timestamptz,
                        (o.original#>>'{game_link,sgo_start}')::timestamptz)<=%s
            ORDER BY p.observation_id LIMIT 1 FOR UPDATE OF g SKIP LOCKED""", (at, at)).fetchone()
        if not due or not _runway(db, CLOSE_LIMIT, optional=False):
            return
        oid, run = due['observation_id'], due['run_id']
        proof = closing_receipts.collect(db, run, [oid], at).get(str(oid)) or {}
        # Give the existing receipt ingest time to finish. Defer busy/missing
        # reads without blocking other fills or touching the pregame cutoff.
        retries = due['close_retries']
        missing = (proof.get('error') == 'unavailable' or not proof.get('frames')
                   or any(frame.get('error') == 'unavailable' for frame in proof['frames']))
        if missing and retries < 2:
            db.execute("""UPDATE public.main_paper_game
                SET close_retries=close_retries+1,retry_after=%s WHERE run_id=%s AND game=%s""",
                (at+timedelta(minutes=(1,5)[retries]),run,due['main_game']))
            return
        packed = b''
        if not missing and not proof.get('error') and proof.get('same_schedule'):
            packet = dict(entry=hashed(dict(proof,frames=[])),frames=proof['frames'])
            packed = zlib.compress(encoded(packet))
        db.execute("""UPDATE public.main_paper_game SET closing_frames=%s
            WHERE run_id=%s AND game=%s AND closing_frames IS NULL""",
            (packed if len(packed) <= CLOSE_LIMIT else b'',run,due['main_game']))
