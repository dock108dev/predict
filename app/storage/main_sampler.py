"""Sample ordinary working heads from the existing maintenance turn. No provider calls."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from time import monotonic
from fractions import Fraction as F

import psycopg

from app.collection.native_trading_identity import expected, link, source_game
from app.comparison import fee_mode, main_first, main_risk, paper_rules
from app.comparison.native_evidence import native_book
from app.comparison.source_clock import exchange_expiry
from app.comparison.pregame_valuation import decimal_display
from . import availability, main_decisions, native_trading, verified_paper
from .native_trading_values import _reference_checked_at
from .store import connect, hashed, stamp


ORIGINAL_RETRY = 'posted-quantity-v1'
SURPLUS_RETRY = 'required-quantity-v2'


def retry_key(original, policy=ORIGINAL_RETRY):
    """Normalize surplus only for provably full orders. Never edit the captured book."""
    row = original['row']
    role = original['classification']
    terms = availability.terms(original)
    identity = [verified_paper.selection_key(row), role['role'], role['anchor'], terms]
    if policy == ORIGINAL_RETRY:
        return hashed(identity)
    if policy != SURPLUS_RETRY:
        raise ValueError('unknown_main_retry_policy')
    if not identity[0]:
        raise ValueError('retry_selection_unverified')
    depth = row['liquidity']
    # Completeness is for the posted ask. Deeper levels beyond the
    # price limit cannot contribute to this order or certify its size.
    lower_bound = depth.get('availability_is_lower_bound')
    economic_skip = original.get('markets') and depth.get('reason') in (
        'edge_below_threshold', main_risk.ODDS_REASON, main_risk.LIQUIDITY_REASON)
    if (depth.get('full_size_supported') is not True or type(lower_bound) is not bool
            or (lower_bound and original['book'].get('complete') is not False)
            or depth.get('price_limit_policy') != 'posted_ask' or (depth.get('reason') and not economic_skip)
            or original['book'].get('reason') or terms['quantity'] is None):
        raise ValueError('retry_depth_unverified')
    available = F(terms['quantity'])
    required = F(depth['modeled_native_quantity'])
    if not (available == F(depth['best_level_quantity']) and available >= required > 0):
        raise ValueError('retry_size_unverified')
    if lower_bound:
        # The full order fits in the visible size, but total supply at
        # the ask is unproven. Keep its original quantity and distinguish
        # a subsequent complete book, even if both show the same size.
        terms['availability_is_lower_bound'] = True
    else:
        # The minimum-liquidity setting gates purchase eligibility at
        # enrollment. It never changes how many contracts we would order.
        terms['quantity'] = str(required)
    return hashed([policy, original['fee_mode']['revision'], *identity])


def current_game(db, original, at, anchors=None):
    old = original['game_link']
    if old.get('status') != 'matched':
        return False
    current = link(original['record']['event'], native_trading.anchors(db, at) if anchors is None else anchors,
                   prior=old)
    return current['status'] == 'matched' and all(current.get(k) == old.get(k)
        for k in ('canonical_game_id','sgo_event_id','native_start','sgo_start','roles'))


def can_execute(db, original, at, *, anchors=None):
    """An independent book must also still refer to the same pregame occurrence."""
    row = original['row']
    head = db.execute("""SELECT record,game_link,active,book->>'reason' reason
        FROM public.native_trading_offer WHERE id=%s AND canonical_game_id=%s""",
        (row['id'], row['canonical_game_id'])).fetchone()
    old = original['game_link']
    if (not head or not head['active'] or head['reason'] or head['record'] != original['record']
            or any(head['game_link'].get(k) != old.get(k) for k in
                   ('status','sgo_event_id','sgo_start','roles','native_start'))
            or not current_game(db, original, at, anchors)):
        return 'occurrence_changed'
    if rules := original.get('markets', {}).get('rules'):
        return paper_rules.screen(original, rules, at)
    return main_first.window(min(stamp(old['sgo_start']), stamp(old['native_start']))-at, row['line_role'])


def price(head, inputs, at, mode, controls, unavailable=None):
    """Value the raw book at its ask. A Dashboard calculation is never an input."""
    book, record, game = head['book'], head['record'], head['game_link']
    saved = head['view']
    start = min(stamp(saved['kickoff']), stamp(game.get('sgo_start') or saved['kickoff']))
    sample = {k: saved[k] for k in ('id','venue','family','side','line','period','revision')}
    sample.update(name=saved['game'], role='unknown', anchor=None, reason=unavailable, covered=False,
                  age=max(0, int((at-stamp(book['received_at'])).total_seconds())), ev=None,
                  price=None, probability=None, liquidity=None)
    if book.get('levels'):
        ask = book['levels'][0]
        sample['price'] = ask['price']
        if ask.get('quantity') is not None:
            sample['liquidity'] = str(F(ask['price'])*F(ask['quantity']))
    if unavailable:
        return sample, None
    ref, until, missing = native_trading.reference(record, game, inputs, at=at)
    if missing or not ref:
        return dict(sample, reason=missing or 'reference_missing'), None
    sample['probability'] = ref['probability']
    try:
        role = main_first.classify(record, ref, inputs, at)
    except ValueError as error:
        return dict(sample, reason=str(error)), None
    sample.update(role=role['role'], anchor=role['anchor'])
    # A known alternate cannot compete in the main-only window. Keep its
    # timing count without running exchange sizing or classifying it stale.
    if (role['role'] == 'alternate' and main_first.OPEN['alternate'] < start-at <= main_first.OPEN['main']):
        return dict(sample, reason='alternate_not_open'), None
    evidence = native_book(book, at=at, known_at=at)
    try:
        price_until = exchange_expiry(book, stamp(book['valid_until'])) if book.get('valid_until') else at
    except (AttributeError, TypeError, ValueError, OverflowError):
        return dict(sample, reason='depth_source_clock_invalid'), None
    if evidence['reason'] or price_until <= at:
        return dict(sample, reason=evidence['reason'] or 'stale'), None
    sample['fresh'] = True
    depth = main_risk.evaluate(book, at=at, expected=expected(record), probability=ref['probability'],
                               fees_enabled=mode['enabled'])
    deadline = min(price_until, until, start, stamp(evidence['current_until']))
    original = candidate(head, role, ref, mode, depth, at, deadline)
    row = original['row']
    ev = depth['modeled_net_ev']
    reason = availability.unavailable(original, at, controls)
    sample.update(ev=ev, covered=reason in (None, 'insufficient_displayed_size', 'effective_odds_out_of_range',
                  'edge_below_threshold', 'confirmed_empty'), reason=reason or main_first.window(start-at,role['role']))
    if sample['reason']:
        return sample, None
    row['calculation_until'] = min(deadline,start-main_first.CLOSE).isoformat()
    return sample, original


def candidate(head, role, ref, mode, depth, at, deadline):
    """Freeze strategy terms alongside unmodified Markets evidence."""
    saved = head['view']
    book, record, game = head['book'], head['record'], head['game_link']
    ev = depth['modeled_net_ev']
    row = {key:saved[key] for key in ('id','venue','game','league','family','period','side','line','kickoff',
           'selection_label','bet_id','native_source','canonical_game_id','revision','posted','times')}
    row.update(line_role=role['role'], liquidity=depth, calculation_until=deadline.isoformat(),
               reference_checked_at=_reference_checked_at(ref),
               calculation=dict(reason=depth['reason'], net_ev_ratio=ev, version=main_risk.VERSION),
               display=dict(posted_odds=depth.get('posted_odds'), effective_odds=depth.get('effective_odds'),
                            fair_odds=ref['fair_odds'], net_ev=None if ev is None else decimal_display(F(ev)*100)+'%'))
    original = dict(row=row, book=book, record=record, game_link=game, reference=ref, fee_mode=mode,
                    paper_policy=main_first.POLICY, classification=role, verification='combined',
                    cutoff=at.isoformat(), version=main_risk.VERSION)
    return original


def price_game(db, game, at):
    """Evaluate the current sides without taking any admission locks or saving decisions."""
    from .native_trading_dashboard import raw_game_offers

    heads = raw_game_offers(db, game, availability.VENUES)
    if not heads:
        return [], []
    anchors = native_trading.anchors(db, at)
    mode, controls = fee_mode.read(db), availability.health(db, at)
    inputs, samples, originals = {}, [], []
    interrupted = availability.interrupted_images(db, heads, at)
    identities = {}
    for i, head in enumerate(heads):
        old = head['game_link']
        event = old.get('sgo_event_id')
        key = hashed([head['record']['event'],old])
        if key not in identities:
            identities[key] = current_game(db, head, at, anchors)
        reason = ('inactive' if not head['active'] else 'stream_interrupted' if i in interrupted else
                  'occurrence_changed' if not identities[key] else None)
        if not reason and event not in inputs:
            rows = native_trading.read_event(db, event, bookmakers=native_trading.math.BEST_BOOKS, dashboard=True)
            inputs[event] = native_trading.reference_inputs(event, rows, at, kickoff=stamp(old['sgo_start']))
        sample, original = price(head, inputs.get(event), at, mode, controls, reason)
        # Only a validated same-start link can identify an earlier exchange
        # window. Preserve the occurrence even when line detail is trimmed.
        if (not reason and old['canonical_game_id'] == game
                and stamp(old['native_start']) == stamp(old['sgo_start'])):
            sample['source_game'] = source_game(head['record']['event'])
        samples.append(sample)
        if original:
            originals.append(original)
    return samples, originals


def _read(db, run, game, kickoff, at, writes):
    from . import main_measurements

    samples, originals = price_game(db, game, at)
    if not samples:
        return
    # The latest in-memory sampling clock is optional. Durable admissions and
    # Stop serialize here, after expensive reads, without any publication lock.
    admission = db.execute("""SELECT statement_timestamp() AS evaluated_at
        FROM public.availability_run WHERE id=%s
        AND stopped_at IS NULL AND NOT pressure FOR NO KEY UPDATE""", (run['id'],)).fetchone()
    if not admission:
        return
    refusal = None
    if originals and not run.get('markets'):
        # Only economic changes (including a newly open member), never an
        # updated receipt id or clock, can start another comparison.
        for o in originals:
            o['evaluated_at'] = admission['evaluated_at'].isoformat()
            o['economic_key'] = retry_key(o, run.get('retry_policy') or ORIGINAL_RETRY)
        opportunity = hashed(sorted({o['economic_key'] for o in originals}))
        for o in originals:
            o['opportunity'] = opportunity
        originals.sort(key=lambda o:(o['row']['line_role'] != 'main',
                                      -F(o['row']['liquidity']['modeled_net_ev']), o['row']['id']))
        refusal = main_decisions.enroll(db, run, game, at, originals)
    return main_measurements.observe(db, run, game, kickoff, at, samples, exclusion=refusal, writes=writes)


def sample_game(db, run, game, kickoff, *, at=None, writes=None):
    return _timed_game(db, run, game, kickoff, at=at, writes=writes)[1]


def _timed_game(db, run, game, kickoff, *, at=None, writes=None):
    with db.transaction():
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        at = at or db.execute('SELECT statement_timestamp() AS at').fetchone()['at']
        if at < run['started_at']:
            return at, None
        return at, _read(db, run, game, kickoff, at, writes)


def _coverage(db, run, failures, writes):
    """A skipped interval never proves recovery. Merge recurring gaps conservatively."""
    if not failures and not writes:
        return
    with db.transaction():
        if not db.execute("""SELECT 1 FROM public.availability_run WHERE id=%s
                AND stopped_at IS NULL FOR NO KEY UPDATE""", (run['id'],)).fetchone():
            return
        previous = {r['reason']:r['ended_at'] for r in db.execute("""SELECT reason,ended_at
            FROM public.availability_gap WHERE run_id=%s AND venue='all'
            AND (left(reason,9)='sampling_' OR left(reason,12)='measurement_')""",(run['id'],))}
        for reason in failures:
            if reason not in previous:
                availability.gap(db,run,'all',reason)
            elif previous[reason]:
                db.execute("""UPDATE public.availability_gap SET ended_at=NULL
                    WHERE run_id=%s AND venue='all' AND reason=%s""", (run['id'],reason))
        if writes and not failures:
            db.execute("""UPDATE public.availability_gap SET ended_at=clock_timestamp()
                WHERE run_id=%s AND ended_at IS NULL AND venue='all'
                  AND (reason='measurement_capacity' OR left(reason,9)='sampling_')""", (run['id'],))


def _connected(database, run, item):
    # Never pass a live transaction or connection across process boundaries.
    with connect(database) as db:
        return _one(db, run, item)


def game_slate(db):
    return db.execute("""WITH slate AS (
            SELECT canonical_game_id AS game,min(starts_at) AS kickoff,
                max(published_at) AS changed,count(*) AS members
            FROM public.native_trading_offer WHERE venue=ANY(%s)
              AND starts_at BETWEEN statement_timestamp() AND statement_timestamp()+interval '24 hours'
            GROUP BY canonical_game_id
        )
        SELECT s.game,least(s.kickoff,e.scheduled_start::timestamptz) AS kickoff,
               s.changed,s.members,p.revision,statement_timestamp() AS at
        FROM slate s LEFT JOIN public.native_trading_sgo_game g ON g.canonical_game_id=s.game
        LEFT JOIN public.current_event e ON e.provider='sportsgameodds' AND e.native_event_id=g.sgo_event_id
        LEFT JOIN public.native_trading_reference_pending p ON p.event_id=g.sgo_event_id
        ORDER BY 2,s.game""", (list(availability.VENUES),)).fetchall()


def sample(db, cache, *, connector=None, maintain=None, pool=None):
    """Process changed eligible games first and rotate earlier games across turns."""
    run = availability.active_run(db)
    if not run or run['paper_policy'] != main_first.POLICY or run['pressure']:
        cache.clear()
        return
    main_decisions.resolve(db)
    slate = game_slate(db)
    for key in cache.keys() - {r['game'] for r in slate}:
        del cache[key]
    due, early = [], []
    for r in slate:
        game, at = r['game'], r['at']
        remaining = r['kickoff']-at
        window = tuple(remaining <= timedelta(minutes=m) for m in (60,30,5))
        key = (run['id'],r['kickoff'],window,r['changed'],r['members'],r['revision'])
        last, sampled = cache.get(game,(None, run['started_at']))
        if window[0] and not window[2]:
            # Markets-driven checks consume publications directly. Sample
            # diagnostics at their reporting cadence, rotating one game per turn.
            if run.get('markets'):
                if not last or last[:3] != key[:3] or at-sampled >= timedelta(seconds=30):
                    early.append((sampled,r,key))
            elif last != key or at-sampled >= main_first.COOLDOWN:
                due.append((r,key))
        elif not last or last[:3] != key[:3] or at-sampled >= timedelta(minutes=1 if window[2] else 5):
            early.append((sampled,r,key))
    if early:
        _, r, key = min(early,key=lambda item:item[0])
        due.append((r,key))
    writes, failures = set(), set()

    def collect(result):
        row, key, reason, written = result
        if reason:
            failures.add(reason)
        else:
            cache[row['game']] = key, row['at']
        writes.update(written)

    if pool is not None:
        # Only two snapshots at once. Drain both before maintenance can
        # change the run generation, even when one child raises.
        from concurrent.futures import wait
        last = monotonic()
        for i in range(0, len(due), 2):
            if maintain and monotonic() - last >= 2:
                maintain(db)
                last = monotonic()
            batch = []
            try:
                for item in due[i:i+2]:
                    batch.append(pool.submit(_connected, db.info.dbname, run, item))
            finally:
                wait(batch)
            for task in batch:
                collect(task.result())
    elif not connector or len(due) < 2:
        for item in due:
            collect(_one(db, run, item))
    else:
        # Each game owns its snapshot. Join both transactions before
        # maintenance updates the run row or it can invalidate both reads.
        # Stop and the shared admission budget still serialize in SQL.
        last = monotonic()
        with connector() as peer, ThreadPoolExecutor(max_workers=1) as pool:
            for i in range(0, len(due), 2):
                if maintain and monotonic() - last >= 2:
                    maintain(db)
                    last = monotonic()
                other = pool.submit(_one, peer, run, due[i+1]) if i+1 < len(due) else None
                collect(_one(db, run, due[i]))
                if other:
                    collect(other.result())
    _coverage(db,run,failures,writes)


def _one(db, run, item):
    row, key = item
    for attempt in range(2):
        try:
            written = set()
            # The slate can precede a queued worker's read by seconds. Use
            # the same clock as the persisted interval, including on retry.
            sampled, reason = _timed_game(db, run, row['game'], row['kickoff'], writes=written)
            return dict(row, at=sampled), key, reason, written
        except psycopg.errors.SerializationFailure:
            # Two eligible games can race for the same budget generation.
            # Reprice from a new snapshot, never reuse the rejected cohort.
            if attempt:
                return row, key, 'sampling_SerializationFailure', set()
        except (ArithmeticError, AttributeError, IndexError, KeyError, TypeError, ValueError, psycopg.Error) as error:
            return row, key, 'sampling_'+type(error).__name__, set()
