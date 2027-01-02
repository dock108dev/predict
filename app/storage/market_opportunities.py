"""Positive Markets intervals. Delivery, admission and verification have distinct clocks."""
from collections import defaultdict
from datetime import timedelta
from fractions import Fraction as F
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from app.collection.native_trading_identity import expected
from app.comparison import fee_mode, main_first, main_risk, paper_rules
from . import availability, main_decisions, main_measurements, main_sampler, native_trading, verified_paper
from .native_trading_values import dashboard_price, projection
from .store import hashed, stamp

UNSENT = ('queued', 'comparison_pending')
READY = (*UNSENT, 'storage_pressure', 'decision_capacity', 'provider_budget', 'provider_budget_unavailable', 'local_cooldown',
         'verification_capacity', 'ordinary_collection_due', 'sgo_purchase_headroom', 'comparison_incomplete')
CLOSE = """UPDATE public.market_opportunity_revision SET closed_at=%s,close_reason=%s,
    status=CASE WHEN status=ANY(%s) THEN %s ELSE status END """


def _alternate(row, ref):
    # Match native_trading_dashboard._dashboard_offer_scope. Native scope
    # and the independent book used to rank purchases can differ.
    if row['line_role'] != 'unknown':
        return row['line_role'] == 'alternate'
    pairs = defaultdict(list)
    for q in ref.get('required_input_prices') or ref['prices']:
        if q.get('venue') and q.get('alternate') is not None:
            pairs[q['venue'], q.get('event_id')].append(q)
    roles = {a['alternate'] for pair in pairs.values() if len(pair) == 2 for a,b in [pair]
             if a['side'] != b['side'] and a['alternate'] == b['alternate']}
    return roles == {True}


def _signals(run, head, inputs, at, mode, cause):
    """Use the exact posted Markets valuation even if the original action expired."""
    record, link, book = head['record'], head['game_link'], head['book']
    rules = run.get('rules')
    if (not mode['enabled'] and not rules) or not head.get('active', True) or book.get('continuity_lost_at'):
        return None, 'market_unavailable'
    ref, until, missing = native_trading.reference(record, link, inputs, at=at)
    if missing or not ref:
        return None, missing or 'reference_missing'
    exclusion = None
    try:
        role = main_first.classify(record, ref, inputs, at)
    except ValueError as error:
        if not rules:
            return None, str(error)
        exclusion = str(error)
        role = dict(role='unknown', anchor=None, distance=None)
    start = min(stamp(link['native_start']), stamp(link['sgo_start']))
    if not rules and (reason := main_first.window(start-at, role['role'])):
        return None, reason
    projected = projection(record, book, link, ref, until, None, at=at, fee_mode=mode)
    row = projected['row']
    ev = row['calculation']['net_ev_ratio']
    if ev is None or not row['calculation_until'] or at >= stamp(row['calculation_until']):
        return None, row['calculation']['reason'] or 'market_unavailable'
    if F(ev) <= 0:
        return None, 'nonpositive'
    bound = run['alternate_odds_limit']
    price = F(row['posted']['native_price_probability'])
    if (row['family'] in ('spread', 'total') and _alternate(row, ref)
            and not dashboard_price(bound) <= price <= dashboard_price(-bound)):
        return None, 'alternate_outside_scope'
    end = stamp(row['calculation_until'])
    close = start - (timedelta(minutes=rules['stop_minutes']) if rules else main_first.CLOSE)
    deadline = end if rules and at >= close else min(end, close)
    # This copy is for provisional sizing only. The actual book still has
    # its original validity and can never stand in for independent evidence.
    depth = main_risk.evaluate(dict(book, valid_until=deadline.isoformat()), at=at,
                               expected=expected(record), probability=ref['probability'], rules=rules)
    row['revision'] = head['view']['revision']
    original = main_sampler.candidate(dict(head, view=row), role, ref, mode, depth, at, deadline)
    market = row['liquidity']
    original['markets'] = dict(cause=cause, ev=ev, quantity=market['modeled_native_quantity'],
        fee=market['modeled_fee_usd'], cost=market['modeled_stake_usd'],
        effective_odds=market['effective_odds'], target_profit_usd=market['target_profit_usd'],
        purchase_range=depth['qualifies'], version=market['version'])
    if rules:
        from .paper_validation import local_check
        local = local_check(original, at)
        # An uncertain in-scope contender can still change the winner. Only
        # an affirmative scope or time exclusion can safely remove it.
        scope = paper_rules.screen(original, rules, at)
        if scope == 'roles_excluded' and exclusion:
            scope = paper_rules.window(start-at, rules['roles'][0], rules)
        uncertain = not scope and bool(exclusion or local != 'consistent') and mode['enabled']
        exclusion = ('fees_disabled' if not mode['enabled'] else scope or exclusion
                     or ('local_' + local if local != 'consistent' else None))
        original['markets'].update(local=local, uncertain=uncertain, exclusion=exclusion, rules=rules, rule_id=run['rule_id'],
            valid_until=end.isoformat(), purchase_range=not exclusion and depth['qualifies'])
    return original, None


def _keys(original):
    """Evidence changes and retryable changes are different equivalence relations."""
    row, ref, book = original['row'], original['reference'], original['book']
    role, link = original['classification'], original['game_link']
    selection = hashed([verified_paper.selection_key(row), row['bet_id'], link['sgo_event_id'],
                        link['roles'], link['native_start'], link['sgo_start']])
    sides = sorted((q.get('venue'), q['side'], str(q.get('line')), q['price_american'], q.get('alternate'))
                   for q in ref.get('required_input_prices') or ref['prices'])
    fee = {name: book['fee'].get(name) for name in
           ('model','coefficient','schedule_revision','book_terms_revision','effective_from','effective_to')}
    material = [selection, role['role'], role['anchor'], ref['book'], sides, fee,
                original['fee_mode']['revision'], book.get('quantity_increment'), book.get('quantity_minimum'),
                book.get('price_bands'), book.get('complete'), original['markets']['ev']]
    # A settings edit always starts a revision. Only new order economics
    # or first-time purchase eligibility can justify another comparison.
    marker = original['markets']
    evidence = material + [marker['rule_id'], marker['exclusion']] if 'rule_id' in marker else material
    terms = availability.terms(original)
    retry_terms = (main_sampler.retry_key(original, main_sampler.SURPLUS_RETRY)
                   if row['liquidity'].get('full_size_supported') else terms)
    return selection, hashed([evidence, terms]), hashed([material, retry_terms])


def observe(db, run, head, inputs, at, mode, cause, reason=None):
    """Called in source order under the drain transaction. Never admit HTTP here."""
    rid, offer = run['id'], head['view']['id']
    original = None
    if not reason:
        original, reason = _signals(run, head, inputs, at, mode, cause)
    if not original:
        db.execute(CLOSE + 'WHERE run_id=%s AND offer_id=%s AND closed_at IS NULL',
                   (at, reason, list(UNSENT), 'superseded', rid, offer))
        return reason
    key, economic, retry = _keys(original)
    marker = original['markets'] if run.get('rules') else None
    current_rows = db.execute("""SELECT id,opportunity_id,economic_key,selection_key,offer_id
        FROM public.market_opportunity_revision WHERE run_id=%s AND closed_at IS NULL
        AND (selection_key=%s OR offer_id=%s)""", (rid,key,offer)).fetchall()
    interval = uuid4()
    for prior in current_rows:
        same = prior['selection_key'] == key
        if same and prior['economic_key'] == economic and prior['offer_id'] == offer:
            if marker and cause.startswith(('exchange:', 'sportsbook:')):
                # Retain at most one later, independently timestamped renewal.
                # Timers and configuration snapshots are never new observations.
                proof = dict(observed_at=at.isoformat(), received_at=original['book']['received_at'],
                             reference_at=original['row']['reference_checked_at'], cause=cause)
                db.execute('''UPDATE public.market_opportunity_revision SET corroboration=%s
                    WHERE id=%s AND corroboration IS NULL AND observed_at < %s
                    AND (observed_at < %s OR observed_at < %s)''',
                    (Jsonb(proof), prior['id'],at,stamp(proof['received_at']),
                     stamp(proof['reference_at']) if proof['reference_at'] else None))
            return marker
        if same:
            interval = prior['opportunity_id']
        db.execute(CLOSE + 'WHERE id=%s',
                   (at, 'revised' if same else 'identity_changed', list(UNSENT), 'superseded', prior['id']))
    # Re-entry has a distinct origin. It does not, by itself, authorize
    # new provider calls on terms that already failed in this game.
    original['economic_key'] = retry
    game = original['row']['canonical_game_id']
    db.execute("""INSERT INTO public.market_opportunity_revision
        (run_id,opportunity_id,game,offer_id,selection_key,cause,observed_at,economic_key,
         purchase_range,original,status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (rid,interval,game,offer,key,cause,at,economic,original['markets']['purchase_range'],Jsonb(original),
         original['markets'].get('exclusion') or 'queued'))
    return marker


def current(db, job, at, *, execution=False, mode=None):
    """Fence a stale claim against closing, remapping and pending invalidations."""
    from . import market_delivery

    original = job['original']
    rid, marker = job['run_id'], original['markets']
    if 'rule_id' in marker and not db.execute("""SELECT 1 FROM public.availability_run
            WHERE id=%s AND coalesce(current_rule_id::text,'0')=%s""", (rid,marker['rule_id'])).fetchone():
        return 'rule_changed'
    if execution and 'rule_id' in marker:
        # A new contender can arrive without touching a frozen peer.
        game = original['row']['canonical_game_id']
        if db.execute("""SELECT 1 FROM public.market_delivery d
                WHERE d.run_id=%s AND (d.lane='authority' OR EXISTS (
                    SELECT 1 FROM unnest(d.offers) AS f(offer) LEFT JOIN public.native_trading_offer h ON h.id=f.offer
                    WHERE h.canonical_game_id=%s OR h.canonical_game_id IS NULL))
                UNION ALL SELECT 1 FROM public.market_delivery_timer t
                JOIN public.market_opportunity_revision m USING(run_id,offer_id)
                WHERE t.run_id=%s AND m.game=%s AND m.closed_at IS NULL
                  AND t.due_at<=clock_timestamp() LIMIT 1""", (rid,game,rid,game)).fetchone():
            return 'revision_pending'
        if db.execute("""SELECT 1 FROM public.market_opportunity_revision m
                WHERE m.run_id=%s AND game=%s AND closed_at IS NULL
                AND (m.original#>>'{markets,exclusion}' IS NULL OR m.original#>>'{markets,uncertain}'='true')
                AND NOT EXISTS (SELECT 1 FROM public.availability_observation o
                    JOIN public.availability_observation w ON w.run_id=o.run_id AND w.episode=o.episode
                    WHERE w.id=%s AND o.original#>>'{markets,revision_id}'=m.id::text) LIMIT 1""",
                (rid, original['row']['canonical_game_id'], job['id'])).fetchone():
            return 'comparison_changed'
    if market_delivery.blocked(db, rid):
        return 'delivery_gap'
    if not db.execute("""SELECT 1 FROM public.market_opportunity_revision
        WHERE run_id=%s AND id=%s AND closed_at IS NULL""", (rid, marker['revision_id'])).fetchone():
        return 'revision_superseded'
    if market_delivery.pending(db, rid, original['row']['id']):
        return 'revision_pending'
    if mode is None:
        mode = fee_mode.read(db)
    if mode['revision'] != original['fee_mode']['revision']:
        return 'fee_mode_changed'
    images = [original]
    if execution:
        if at >= stamp(job['result']['decision']['valid_until']):
            return 'comparison_expired'
        # Keep checks for every frozen peer, including role changes, without
        # a separate delivery scan and open-revision lookup for each member.
        peers = db.execute("""SELECT o.original,m.id AS open_revision
                FROM public.availability_observation o JOIN public.availability_observation w
                  ON w.run_id=o.run_id AND w.episode=o.episode
                LEFT JOIN public.market_opportunity_revision m ON m.run_id=o.run_id
                  AND m.id=(o.original#>>'{markets,revision_id}')::bigint AND m.closed_at IS NULL
                WHERE w.id=%s AND o.id<>w.id""", (job['id'],)).fetchall()
        if any(peer['open_revision'] is None for peer in peers):
            return 'comparison_changed'
        if peers and market_delivery.pending(db, rid, [p['original']['row']['id'] for p in peers]):
            return 'comparison_changed'
        images.extend(p['original'] for p in peers)
    if availability.interrupted_images(db, images, at):
        return 'stream_interrupted'
    return main_sampler.can_execute(db, original, at)


def _admit(db, run, game, at, capacity, controls, anchors):
    source = ("SELECT id,evidence AS original FROM public.paper_revision_evidence" if run.get('rules')
              else "SELECT id,original FROM public.market_opportunity_revision")
    rows = db.execute(source + """ WHERE run_id=%s AND game=%s AND closed_at IS NULL
        ORDER BY purchase_range DESC,id""", (run['id'],game)).fetchall()
    originals = []
    for row in rows:
        original = row['original']
        if original['markets'].get('uncertain'):
            return 'comparison_incomplete'
        if original['markets'].get('exclusion'):
            continue
        if run.get('rules') and original['markets'].get('rule_id') != run['rule_id']:
            return 'rule_changed'
        original['markets']['revision_id'] = row['id']
        original['evaluated_at'] = original['cutoff'] = at.isoformat()
        if at >= stamp(original['row']['calculation_until']):
            return 'purchase_closed'
        reason = availability.unavailable(original, at, controls, check_strategy=False)
        if reason or (reason := main_sampler.can_execute(db, original, at, anchors=anchors)):
            return reason
        originals.append(original)
    if availability.interrupted_images(db, originals, at):
        return 'stream_interrupted'
    if (run.get('rules') and (capacity or {}).get('sportsgameodds', {}).get('defer_weak')
            and not any(o['markets']['purchase_range'] for o in originals)):
        return 'sgo_purchase_headroom'
    opportunity = hashed(sorted(o['economic_key'] for o in originals))
    for original in originals:
        original['opportunity'] = opportunity
    return main_decisions.enroll(db, run, game, at, originals, capacity=capacity)


def _schedule(db, run, at, capacity):
    # Do not queue unbounded groups against a clock that starts at admission.
    # Leave work durable until a reader can actually service it.
    from . import market_delivery
    rid = run['id']
    if market_delivery.blocked(db, rid):
        db.execute("""UPDATE public.market_opportunity_revision SET status='delivery_gap'
            WHERE run_id=%s AND closed_at IS NULL AND status=ANY(%s)""", (rid,list(READY)))
        return
    if not db.execute("""SELECT 1 FROM public.market_opportunity_revision
            WHERE run_id=%s AND closed_at IS NULL AND status=ANY(%s) LIMIT 1""",
            (rid, list(READY))).fetchone():
        return
    busy = {r['venue'] for r in db.execute("""SELECT venue FROM public.availability_observation
        WHERE run_id=%s AND disposition IN ('pending','checking')
        UNION SELECT o.venue FROM public.verified_paper_attempt p
        JOIN public.availability_observation o ON o.id=p.observation_id
        WHERE p.run_id=%s AND p.status IN ('waiting','checking')""",
        (rid,rid))}
    if busy.issuperset(availability.VENUES):
        return
    # Rotate within each priority class. A game with no checks precedes
    # previously serviced games, then the oldest last admission goes first.
    # Never split a game when one of the venues has work in flight.
    games = db.execute("""WITH due AS (
        SELECT game,array_agg(DISTINCT original#>>'{row,venue}') AS venues,
            bool_or(purchase_range) AS priority,min(id) AS first
        FROM public.market_opportunity_revision
        WHERE run_id=%s AND closed_at IS NULL AND original#>>'{markets,exclusion}' IS NULL
        GROUP BY game HAVING bool_or(status=ANY(%s)))
        SELECT game,venues FROM due
        LEFT JOIN LATERAL (SELECT id AS last_turn FROM public.availability_observation
            WHERE run_id=%s AND original->>'paper_policy'='main-first-v1'
              AND original#>>'{row,canonical_game_id}'=due.game ORDER BY id DESC LIMIT 1) t ON true
        ORDER BY priority DESC,last_turn NULLS FIRST,first""", (rid,list(READY),rid))
    # One repeatable-read admission cut and one clock. Dispatch and save
    # each read their own live controls and occurrence evidence.
    controls = anchors = None
    for row in games.fetchall():
        if busy.intersection(row['venues']):
            continue
        if controls is None:
            controls = availability.health(db, at)
            anchors = native_trading.anchors(db, at)
        reason = _admit(db, run, row['game'], at, capacity, controls, anchors)
        if reason and run.get('rules') and reason in READY:
            db.execute("""UPDATE public.market_opportunity_revision SET status=%s,
                admission_faults=jsonb_build_object(%s::text,%s::timestamptz) || coalesce(admission_faults,'{}')
                WHERE run_id=%s AND game=%s AND closed_at IS NULL AND status=ANY(%s) AND status<>%s""",
                (reason,reason,at,rid,row['game'],list(READY),reason))
        elif reason:
            db.execute("""UPDATE public.market_opportunity_revision SET status=%s
                WHERE run_id=%s AND game=%s AND closed_at IS NULL AND status=ANY(%s) AND status<>%s""",
                (reason,rid,row['game'],list(READY),reason))
        else:
            busy.update(row['venues'])
            if busy.issuperset(availability.VENUES):
                break


def decision_space_full(db):
    # Delivery already checks the same shared SQL and disk runway.
    return main_measurements._charge(db) + main_measurements.WINDOW_POOL > main_measurements.BUDGET


def _renewals(db, rid):
    """Sample one later unchanged top level, without another publication packet.

    Run only at a contiguous frontier. Never replace an original, extend
    a deadline, reopen a comparison or treat this as a sportsbook receipt.
    """
    with db.transaction() as optional:
        changed = db.execute("""WITH confirmations AS (
            SELECT m.id,h.published_at,h.snapshot_id,h.book->>'received_at' AS received
            FROM public.paper_revision_evidence m
            JOIN public.native_trading_offer h ON h.id=m.offer_id AND h.canonical_game_id=m.game
            WHERE m.run_id=%s AND m.closed_at IS NULL AND m.corroboration IS NULL
              AND h.active AND h.published_at>m.observed_at AND h.book->>'reason' IS NULL
              AND (h.book->>'received_at')::timestamptz>m.observed_at
              AND (h.book->>'received_at')::timestamptz<=h.published_at
              AND h.book#>'{levels,0}'=m.evidence#>'{book,levels,0}'
              AND h.book->'contract'=m.evidence#>'{book,contract}'
            ORDER BY m.id LIMIT 24)
            UPDATE public.market_opportunity_revision m
            SET corroboration=jsonb_build_object('exchange_only',true,'observed_at',c.published_at,
                'received_at',c.received,'revision',c.snapshot_id)
            FROM confirmations c WHERE m.id=c.id""",(rid,)).rowcount
        if changed and decision_space_full(db):
            raise psycopg.Rollback(optional)


def _turn(db, run, capacity):
    from . import market_delivery

    at = run['stopped_at'] or db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
    if run['pressure'] and not run['stopped_at']:
        return
    with db.transaction():
        caught_up = market_delivery.drain(db,run,at)
        if run['stopped_at'] and (caught_up or market_delivery.blocked(db, run['id'])):
            db.execute(CLOSE + 'WHERE run_id=%s AND closed_at IS NULL',
                       (at,'stopped',list(UNSENT),'stopped',run['id']))
        elif caught_up or market_delivery.blocked(db, run['id']):
            _schedule(db, run, db.execute('SELECT clock_timestamp() AS at').fetchone()['at'], capacity)
            if caught_up and run.get('rules'):
                _renewals(db,run['id'])


def maintain(db, capacity=None):
    """Drain an active run and finish pre-Stop history without new requests."""
    try:
        with db.transaction():
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
            rows = db.execute("""SELECT id,started_at,stopped_at,pressure,true AS markets,
                    settings->>'version' AS policy, to_jsonb(r)->>'current_rule_id' AS rule_id,
                    settings->>'paper_policy' AS paper_policy,settings->>'retry_policy' AS retry_policy,
                    settings->'alternate_odds_limit' AS alternate_odds_limit
                FROM public.availability_run r WHERE settings->>'version' IN ('markets-1','markets-2')
                  AND (stopped_at IS NULL OR EXISTS (SELECT 1 FROM public.market_delivery d WHERE d.run_id=r.id)
                    OR EXISTS (SELECT 1 FROM public.market_delivery_timer t WHERE t.run_id=r.id)
                    OR EXISTS (SELECT 1 FROM public.market_opportunity_revision m
                        WHERE m.run_id=r.id AND m.closed_at IS NULL))
                ORDER BY started_at DESC FOR NO KEY UPDATE SKIP LOCKED""").fetchall()
            for run in rows:
                if run['policy'] == 'markets-2':
                    if run['rule_id']:
                        run['rules'] = db.execute('SELECT rules FROM public.paper_rule WHERE id=%s',
                                                  (run['rule_id'],)).fetchone()['rules']
                    else:
                        run.update(rule_id='0',rules=paper_rules.DEFAULTS)
                _turn(db,run,capacity)
            return any(not run['stopped_at'] for run in rows)
    except psycopg.errors.SerializationFailure:
        # The entire turn rolls back. Every unacknowledged cause is still pending.
        return True
