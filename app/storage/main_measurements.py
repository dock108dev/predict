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
# A nested share of the actual installation. The hosted profile leaves
# 8 GiB for other writers even if only Paper grows. Never borrow board space.
BUDGET = storage.SQL_BYTE_CAP * 9 // 10
WINDOW_POOL = min(storage.GIB, BUDGET // 16)
ORIGINAL_LIMIT = 128 * KIB
RESULT_LIMIT = 128 * KIB
EXECUTION_LIMIT = 64 * KIB
CLOSE_LIMIT = 8 * KIB
# Keep ordinary summaries inline on a PostgreSQL page. Toasting a large
# value on every sampled update amplified transient writes in slate replay.
WINDOW_LIMIT = 1536
LINE_LIMIT = 6
PURCHASE_VERSION = 'eligible-roles-v2'
SKIP_REASONS = ('edge_below_threshold', 'effective_odds_out_of_range', 'insufficient_displayed_size')
ATTEMPT_LIMIT = 4
CONTENDER_LIMIT = 16
# Start in minutes to kickoff, sample spacing in seconds. Never poll a provider.
PHASES = {'early': (1440, 300), 'main': (60, 30), 'both': (30, 30), 'closing': (5, 60)}


def _phase(seconds):
    return next((p for p in reversed(PHASES) if 0 < seconds <= 60 * PHASES[p][0]), None)


def _windows(db):
    return db.execute("""SELECT pg_total_relation_size('public.main_paper_window') AS n""").fetchone()['n']


def _holds(db):
    # Only unresolved work can require future writes. Avoid sorting and
    # expanding the entire lifetime ledger on every consumer acknowledgement.
    from . import paper_health
    query = """WITH review AS (
        SELECT id FROM public.availability_run WHERE settings->>'paper_policy'=%s
    ), checks AS (
        SELECT o.persisted_at IS NULL AS pending, o.disposition='confirmed' AS confirmed,
            o.run_id, o.episode
        FROM public.availability_observation o JOIN review r ON r.id=o.run_id
        WHERE o.persisted_at IS NULL OR (o.disposition='confirmed' AND NOT o.cohort_complete) OR
            (o.disposition IN ('interrupted','stopped','late','inconclusive')
             AND NOT coalesce(o.result ?& array['exchange','sportsbook'],false))
    ), jobs AS (
        SELECT p.status='filled' AS filled, g.closing_frames IS NULL AS due,
            p.status IN ('waiting','checking') OR
               (p.claimed_at IS NOT NULL AND p.execution IS NULL) AS unfinished
        FROM public.verified_paper_attempt p JOIN review r ON r.id=p.run_id
        LEFT JOIN public.main_paper_game g ON g.run_id=p.run_id AND g.game=p.main_game
        WHERE p.status IN ('waiting','checking','filled') OR
            (p.claimed_at IS NOT NULL AND p.execution IS NULL)
    ) SELECT count(*) FILTER(WHERE filled AND due) AS closes, count(*) FILTER(WHERE filled) AS fills,
        (SELECT count(*) FROM checks WHERE pending OR NOT confirmed) AS checks,
        count(*) FILTER(WHERE unfinished) + (SELECT count(*) FROM checks c WHERE pending OR
            (confirmed AND NOT EXISTS (SELECT FROM public.availability_observation o
                JOIN public.verified_paper_attempt p ON p.observation_id=o.id
                WHERE o.run_id=c.run_id AND o.episode=c.episode AND NOT o.cohort_complete OFFSET 0))) AS executions FROM jobs"""
    # The pre-reviewer migration fixture can still drain the old ledger.
    if not paper_health.installed(db):
        query = query.replace('NOT o.cohort_complete', 'true')
    row = db.execute(query, (POLICY,)).fetchone()
    return (row['closes'] * 3 * CLOSE_LIMIT + row['checks'] * 3 * RESULT_LIMIT
            + row['executions'] * 2 * EXECUTION_LIMIT), row['fills']


def _physical(db):
    growth = db.execute("""SELECT pg_total_relation_size('public.availability_observation')
        + pg_total_relation_size('public.verified_paper_attempt')
        + pg_total_relation_size('public.availability_gap') - initial_bytes AS shared,
        pg_total_relation_size('public.main_paper_game')+pg_total_relation_size('public.main_paper_budget')
        AS dedicated FROM public.main_paper_budget""").fetchone()
    # Charge allocated pages including TOAST, indexes, old failed queues
    # and dead pages awaiting vacuum. The shared SQL guard separately counts
    # all pre-installation pages, including any reused by later observations.
    history = db.execute("""SELECT pg_total_relation_size('public.market_opportunity_revision')
        + coalesce(pg_total_relation_size(to_regclass('public.paper_reference')),0)
        + coalesce(pg_total_relation_size(to_regclass('public.paper_storage_sample')),0)
        + pg_total_relation_size('public.market_grade_history')
        + pg_total_relation_size('public.market_delivery_cursor')
        + pg_total_relation_size('public.market_delivery_gap')
        + coalesce(pg_total_relation_size(to_regclass('public.paper_game_claim')),0)
        + coalesce(pg_total_relation_size(to_regclass('public.paper_rule')),0) AS bytes,
        pg_total_relation_size('public.market_delivery')
        + pg_total_relation_size('public.market_delivery_timer') AS delivery""").fetchone()
    return history['bytes'] + growth['dedicated'] + max(growth['shared'], 0), history['delivery']


def _decision_cost(db):
    retained, delivery = _physical(db)
    holds, fills = _holds(db)
    clocks = db.execute("""SELECT min(o.detected_at) AS first, max(o.detected_at) AS last
        FROM public.availability_observation o JOIN public.availability_run r ON r.id=o.run_id
        WHERE r.settings->>'paper_policy'=%s""", (POLICY,)).fetchone()
    return dict(charged=retained + delivery + holds, retained=retained, reservations=holds,
                delivery=delivery, fills=fills, **clocks)


def _charge(db):
    return sum(_physical(db)) + _holds(db)[0]


def _pool(used, limit, margin=0):
    return dict(used_bytes=used, limit_bytes=limit, margin_bytes=margin,
                remaining_bytes=max(0, limit - used - margin))


def _member_bytes(size):
    return 3 * (size + RESULT_LIMIT) + 2 * EXECUTION_LIMIT + 3 * CLOSE_LIMIT + 32 * KIB


def _forecast(free, per_fill):
    # The final fill must first clear admission. Even a single member with
    # a zero-byte original needs more than many completed purchases. Its
    # reservation is released as it settles, so do not charge it twice.
    first = max(per_fill, _member_bytes(0))
    return 0 if free < first else 1 + (free - first) // per_fill


def reviewer_storage(db):
    """Shared across all runs. Report the same charge used by admission.

    The delivery sublimit is nested in decisions. Its last packet allowance
    and the optional window writer's minimum headroom are unavailable to the
    next append. Forecast scenarios never grant permission to write.
    """
    from .market_delivery import DELIVERY_LIMIT, PACKET_LIMIT, queue_usage

    cost = _decision_cost(db)
    live = queue_usage(db)
    oldest = live['oldest']
    decision = _pool(cost['charged'], BUDGET - WINDOW_POOL)
    windows = _pool(_windows(db), WINDOW_POOL, 64 * KIB)
    delivery = _pool(live['bytes'], DELIVERY_LIMIT, PACKET_LIMIT)
    pools = dict(decision=decision, windows=windows, delivery=delivery)
    limiting = min(pools, key=lambda k: pools[k]['remaining_bytes'] / max(1, pools[k]['limit_bytes']))
    # Mix across runs, including failed attempts and revisions without fills.
    # Avoid extrapolating a single burst. Compare historical bytes per fill
    # with a double-cost slate and a full pending close for every new fill.
    estimate = per_fill = None
    if cost['fills'] >= 10 and cost['last'] - cost['first'] >= timedelta(days=1):
        per_fill = max(1, cost['retained'] // cost['fills'])
        free = decision['remaining_bytes']
        estimate = [_forecast(free, 2 * per_fill + 3 * CLOSE_LIMIT), _forecast(free, per_fill)]
    return dict(**pools, physical_delivery_bytes=cost['delivery'], limiting_pool=limiting, oldest_pending=oldest.isoformat() if oldest else None,
                reservations=cost['reservations'], fills=cost['fills'], retained_bytes=cost['retained'],
                retained_bytes_per_fill=per_fill, forecast_fills=estimate)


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
    markets = bool(run.get('markets'))
    if not originals or (not markets and len(originals) > CONTENDER_LIMIT):
        return 'comparison_capacity'
    sizes = [len(encoded(item)) for item in originals]
    if max(sizes) > ORIGINAL_LIMIT:
        return 'evidence_too_large'
    needed = sum(_member_bytes(size) for size in sizes)
    if run.get('pressure'):
        return 'storage_pressure'
    # Serialize across games even on repeatable-read snapshots. A stale
    # concurrent admission loses to a serialization failure before enrolling.
    db.execute('SELECT generation FROM public.main_paper_budget WHERE singleton FOR UPDATE')
    if not markets and db.execute('''SELECT 1 FROM public.main_paper_game
            WHERE run_id=%s AND game=%s AND attempts>=%s''', (run['id'],game,ATTEMPT_LIMIT)).fetchone():
        return 'attempt_capacity'
    holds, _ = _holds(db)
    if not _runway(db, needed + (holds + 2) // 3, optional=False):
        return 'storage_pressure'
    if sum(_physical(db)) + holds + needed > BUDGET - WINDOW_POOL:
        return 'decision_capacity'
    db.execute('UPDATE public.main_paper_budget SET generation=generation+1 WHERE singleton')
    saved = db.execute("""INSERT INTO public.main_paper_game AS g(run_id,game,attempts,market_driven)
        VALUES (%s,%s,1,%s) ON CONFLICT(run_id,game) DO UPDATE SET attempts=g.attempts+1
        WHERE g.market_driven OR g.attempts<%s""", (run['id'], game, markets, ATTEMPT_LIMIT))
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
                                  skipped=0, rejected=0, waiting=0, unclassified=0, reference=0)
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
            outcome = 'skipped' if reason in SKIP_REASONS else 'rejected' if reason else 'qualified'
            if counts[outcome] is not None:
                counts[outcome] += 1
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
    sources = set(window.get('sources', ()))
    sources.update(s['source_game'] for s in samples if s.get('source_game'))
    if sources:
        # Keep identity independent of the six optional lines. If IDs churn,
        # retain a bounded subset rather than crowding out measurement totals.
        window['sources'] = sorted(sources)[:LINE_LIMIT]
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


def _split_saved_skips(counts, reasons):
    """Older windows counted policy skips as rejections, even for omitted lines."""
    if not counts or 'skipped' in counts:
        return
    combined = counts['rejected']
    skipped = sum(reasons.get(reason, 0) for reason in SKIP_REASONS)
    # A bounded reason map can lose an entire category. Keep known totals
    # intact without attributing an unknown remainder to either bucket.
    incomplete = 'other' in reasons and not all(key in reasons for key in SKIP_REASONS)
    if combined is None or skipped > combined or (incomplete and skipped < combined):
        counts.update(skipped=None, rejected=None)
    else:
        counts.update(skipped=skipped, rejected=combined-skipped)


def _unpack(payload):
    window = json.loads(zlib.decompress(payload))
    _split_saved_skips(window.get('purchase'), window['reasons'])
    earlier = window.get('earlier_window')
    if earlier:
        _split_saved_skips(window.get('earlier_screening'), earlier['reasons'])
        _split_saved_skips(earlier.get('purchase'), earlier['reasons'])
    return window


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
    skipped = sum(reasons.get(key, 0) for key in SKIP_REASONS)
    rejected = sum(reasons.get(key, 0) for key in (
        'confirmed_empty', 'alternate_not_open', 'main_not_open', 'purchase_closed'))
    # Once the bounded reason map overflowed, omitted causes are unknowable.
    known = 'other' not in reasons
    return dict(seen=seen, evaluated=evaluated, skipped=skipped if known else None,
                rejected=rejected if known else None, qualified=evaluated-skipped-rejected if known else None,
                stale=reasons.get('stale', 0 if known else None))


def _contracts(key, window, overview):
    """Keep just the identity index on the overview, not every line's price history."""
    for interval in (window, window.get('earlier_window')):
        if not interval:
            continue
        lines = interval.pop('lines') if overview else interval['lines']
        for line in lines:
            venue, cid = line.get('venue'), line.get('id')
            if not venue or not cid:
                continue
            # A matched line must have passed the sampler's occurrence check.
            unchecked = ('occurrence_changed', 'inactive', 'stream_interrupted')
            if (key.startswith('source:' + venue + ':')
                    or any(line[end]['reason'] not in unchecked for end in ('open', 'last'))):
                yield venue, cid


def _source_keys(db, rid, games, contracts):
    """Use one verified owner at the same kickoff. Never group by display name."""
    from .availability import VENUES

    prefixes = tuple('source:' + venue + ':' for venue in VENUES)
    matched = ('canonical:', 'source:sportsgameodds:')
    pending = {key for key, item in games.items() if key.startswith(prefixes)
               and not item['attempts'] and not item.get('cohorts')}
    if not pending:
        return {}
    owners = {key: set() for key in pending}
    # The same provider contract can survive the transition on both sides
    # of a match. This proof stays in older exports after live offers expire.
    prior = {}
    for key in pending:
        for contract in contracts[key]:
            if key.startswith('source:' + contract[0] + ':'):
                prior[contract] = key if prior.get(contract, key) == key else None
    for key, item in games.items():
        if not key.startswith(matched):
            continue
        for window in item['windows'].values():
            for source in window.get('sources', ()):
                if source in owners:
                    owners[source].add(key)
        for contract in contracts.get(key, ()):
            if prior.get(contract):
                owners[prior[contract]].add(key)

    # Older summaries may have retained different lines after matching.
    # Look up only their contract IDs, never a price or a similar team name.
    # A later publication outside the study cannot establish its history.
    ids = {cid: key for (_, cid), key in prior.items() if key and not owners[key]}
    if ids:
        for row in db.execute("""SELECT o.id, o.canonical_game_id AS game, o.starts_at,
                'source:' || o.venue || ':' || coalesce(o.record#>>'{event,occurrence_id}',
                                                       o.record#>>'{event,id}') AS source
            FROM public.native_trading_offer o
            JOIN public.native_trading_sgo_game g USING (canonical_game_id)
            JOIN public.availability_run r ON r.id=%s
            WHERE o.id=ANY(%s) AND o.game_link->>'status'='matched'
              AND o.game_link->>'sgo_event_id'=g.sgo_event_id
              AND o.game_link->>'canonical_game_id'=o.canonical_game_id
              AND o.starts_at=(o.game_link->>'sgo_start')::timestamptz
              AND o.starts_at=(o.game_link->>'native_start')::timestamptz
              AND o.published_at BETWEEN r.started_at AND coalesce(r.stopped_at,statement_timestamp())""",
              (rid, list(ids))):
            source = ids[row['id']]
            if row['source'] == source and row['starts_at'] == stamp(games[source]['kickoff']):
                owners[source].add(row['game'])

    resolved = {}
    for source, matches in owners.items():
        if len(matches) != 1:
            continue
        target = next(iter(matches))
        if target not in games or not target.startswith(matched):
            continue
        kickoff = stamp(games[source]['kickoff'])
        if (stamp(games[target]['kickoff']) == kickoff
                and all(stamp(w['kickoff']) == kickoff for key in (source, target)
                        for w in games[key]['windows'].values())):
            resolved[source] = target
    return resolved


def _reconcile(db, rid, games, selected, contracts):
    # Preserve original windows separately. Two exchanges can observe the
    # same moment. Their counters cannot be added to the matched timeline.
    aliases = _source_keys(db, rid, games, contracts)
    for source, key in sorted(aliases.items()):
        prior = games.pop(source)
        target = games[key]
        target.setdefault('source_history', {})[source] = prior['windows']
        target['first_at'] = min(target['first_at'], prior['first_at'])
        target['last_at'] = max(target['last_at'], prior['last_at'])
    if selected in (None, '*'):
        return
    selected = aliases.get(selected, selected)
    for key, item in games.items():
        if selected != key:
            for windows in (item['windows'], *item.get('source_history', {}).values()):
                for window in windows.values():
                    window.pop('lines', None)
                    window.get('earlier_window', {}).pop('lines', None)


def report(db, run, *, game=None):
    rid = run['id'] if isinstance(run, dict) else run
    games, contracts = {}, {}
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
        contracts.setdefault(row['game'], set()).update(_contracts(row['game'], window, game is None))
        item = games.setdefault(row['game'], dict(game=row['game'], name=window.get('name'),
            kickoff=window['kickoff'], first_at=window['first_at'], last_at=window['last_at'],
            samples=0, eligible=False, max_qualifying=None, gaps=0, reasons=Counter(),
            windows={}, attempts=row['attempts']))
        item['windows'][row['phase']] = window
        item['last_at'] = window['last_at']
        item['samples'] += window['samples']
        item['gaps'] += window['gaps']
        item['reasons'].update(window['reasons'])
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
        item['first_at'] = min(item['first_at'],at)
        item['last_at'] = max(item['last_at'],at)
        phase = _phase((stamp(row['kickoff'])-row['sampled']).total_seconds()) if row['kickoff'] else None
        item.setdefault('cohorts', []).append(dict(phase=phase, at=at, members=row['members'],
                                                  episode=str(row['episode'])))
        if phase not in item['windows']:
            item['gaps'] += 1
            item['reasons']['measurement_missing'] += 1
    _reconcile(db, rid, games, game, contracts)
    for item in games.values():
        peaks = item['peaks'] = version_peaks(item)
        item['sampled_purchase'] = bool(peaks)
        if peaks:
            version = PURCHASE_VERSION if PURCHASE_VERSION in peaks else next(iter(peaks))
            latest = peaks[version]
            item.update(peak_version=version, max_qualifying=latest['max_qualifying'],
                        eligible=latest['eligible'], purchase_gaps=latest['gaps'])
        item['peak_incomplete'] = bool(item.get('purchase_gaps'))
    by_version = peak_counts(games.values())
    # The compatibility fields describe a single population only. Mixed
    # studies retain one row per definition and a distinct occurrence count.
    fields = ('eligible','incomplete_positive','unknown','zero','one','multiple')
    counts = next(iter(by_version.values()), {})
    summary = {key: counts.get(key, 0) if len(by_version) <= 1 else None for key in fields}
    sampled = sum(g['sampled_purchase'] for g in games.values())
    capacity = reviewer_storage(db)
    used = capacity['decision']['used_bytes'] + capacity['windows']['used_bytes']
    return dict(games=list(games.values()), observed=len(games), sampled=sampled, skip_reasons=list(SKIP_REASONS),
                measurement_versions=sorted(by_version), by_version=by_version,
                outside=len(games)-sampled, budget_bytes=BUDGET, used_bytes=used, storage=capacity,
                **summary)


def version_peaks(game):
    """One occurrence can span two definitions. Never transfer its old peak."""
    peaks, intervals = {}, []

    def add(version, peak, eligible, gaps):
        row = peaks.setdefault(version, dict(max_qualifying=None, eligible=False, gaps=0, attempts=0))
        if peak is not None:
            row['max_qualifying'] = max(row['max_qualifying'] or 0, peak)
        row['eligible'] |= eligible
        row['gaps'] += gaps
        return row

    for phase, window in game.get('windows', {}).items():
        if phase not in ('main','both'):
            continue
        for w in (window, window.get('earlier_window')):
            if w:
                version = w.get('measurement_version', 'legacy')
                add(version, w.get('max_qualifying'), bool(w.get('eligible')), w.get('gaps', 1))
                intervals.append((phase, version, w))
    # Pre-match purchase checks are evidence of a sampled but incomplete
    # window. Never substitute a zero or add their peaks to a matched one.
    for windows in game.get('source_history', {}).values():
        for phase, window in windows.items():
            if phase in ('main', 'both'):
                for w in (window, window.get('earlier_window')):
                    if w:
                        add(w.get('measurement_version', 'legacy'), None, False, 1)
    for group in game.get('cohorts', ()):
        version = next((v for phase, v, w in intervals if group['phase'] == phase
                        and stamp(w['first_at']) <= stamp(group['at']) <= stamp(w['last_at'])), None)
        row = add(version or 'comparison-only', group['members'], True, int(version is None))
        row['attempts'] += 1
    if game.get('attempts') and not game.get('cohorts'):
        # Historical ZIPs predate cohort clocks. Only attribute comparisons
        # when there is a single definition. Leave ambiguous counts unknown.
        if len(peaks) > 1:
            for row in peaks.values():
                row['attempts'] = None
        else:
            version = next(iter(peaks), 'comparison-only')
            add(version, game.get('max_qualifying'), True, int(not peaks))['attempts'] = game['attempts']
    for row in peaks.values():
        if row['gaps'] and row['max_qualifying'] == 0:
            row['max_qualifying'] = None
    return peaks


def peak_counts(games):
    """Reproduce the same per-definition denominator from an unfiltered export."""
    groups = {}
    for game in games:
        for version, row in version_peaks(game).items():
            groups.setdefault(version, []).append(row)
    result = {}
    for version, rows in sorted(groups.items()):
        peaks = [r['max_qualifying'] for r in rows]
        positives = [r for r in rows if r['max_qualifying']]
        missing = (sum(not r['attempts'] for r in positives)
                   if all(r['attempts'] is not None for r in positives) else None)
        result[version] = dict(sampled=len(rows), eligible=sum(r['eligible'] for r in rows),
            unknown=peaks.count(None), zero=peaks.count(0), one=peaks.count(1),
            multiple=sum((p or 0)>1 for p in peaks), without_comparison=missing,
            incomplete_positive=sum(bool(r['gaps']) for r in positives))
    return result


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
