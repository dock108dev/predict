"""Run controls and ordered evidence at native and SGO commit boundaries."""
from datetime import timedelta, timezone
from fractions import Fraction
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.collection.runtime_status import LATEST_HTTP_PAUSES_SQL
from app.comparison import fee_mode, main_first
from app.comparison.net_win import MINIMUM_EV, rounded_ev
from . import verified_paper
from .store import encoded, hashed, stamp

VENUES = ('kalshi', 'polymarket_us')
SETTINGS = dict(version='availability-1', net_win_usd='25', minimum_ev='3/100',
                minimum_price='1/6', maximum_price='5/6', dispatch_target_ms=1000,
                result_window_ms=5000, reference='sportsgameodds', venues=list(VENUES))
WINDOW = timedelta(milliseconds=SETTINGS['result_window_ms'])


def control(db, action, expected_run, rule_id=None):
    """A stale tab cannot stop a later run or restart one the owner stopped."""
    from app.research.workspace import SelectionError
    from .native_trading import PUBLICATION_LOCK

    with db.transaction():
        # Ordinary repeatable-read publishers acquire this fence *before*
        # their snapshot. Drain them before closing the run and its queue.
        db.execute('SELECT pg_advisory_xact_lock(%s)', (PUBLICATION_LOCK,))
        prior = db.execute("""SELECT id::text,stopped_at FROM public.availability_run
            ORDER BY started_at DESC LIMIT 1 FOR UPDATE""").fetchone()
        active = prior and prior['stopped_at'] is None
        if (prior and prior['id']) != expected_run or action not in ('start', 'start_paper', 'start_main', 'start_markets', 'start_reviewer', 'stop'):
            raise SelectionError('Study changed. Refresh before changing the run.')
        if action in ('start', 'start_paper', 'start_main', 'start_markets', 'start_reviewer') and not active:
            run = str(uuid4())
            settings = SETTINGS
            if action == 'start_paper':
                settings = dict(SETTINGS, paper_policy=verified_paper.POLICY, execution_window_ms=5000)
            elif action in ('start_main', 'start_markets', 'start_reviewer'):
                from app.comparison import main_risk
                from .main_sampler import ORIGINAL_RETRY
                settings = dict(version='availability-2', paper_policy=main_first.POLICY, retry_policy=ORIGINAL_RETRY,
                    calculation=main_risk.VERSION, risk_usd='10', minimum_ev='3/100', odds=[-300, 300],
                    observation_hours=24, main_minutes=60, alternate_minutes=30, stop_minutes=5,
                    cooldown_seconds=int(main_first.COOLDOWN.total_seconds()), execution_window_ms=5000,
                    dispatch_target_ms=1000, result_window_ms=5000, reference='sportsgameodds', venues=list(VENUES))
                if action in ('start_markets', 'start_reviewer'):
                    from .main_sampler import SURPLUS_RETRY
                    from .native_trading_dashboard import ALTERNATE_ODDS_LIMIT
                    settings.update(version='markets-1', retry_policy=SURPLUS_RETRY, cooldown_seconds=0,
                                    discovery='positive_after_fees', net_win_usd='25',
                                    alternate_odds_limit=ALTERNATE_ODDS_LIMIT, admission='markets_first')
            if action == 'start_reviewer':
                from .paper_configuration import latest
                version, rules = latest(db)
                if rule_id is not None and rule_id != version:
                    raise SelectionError('Paper rules changed. Refresh before starting.')
                settings.update(version='markets-2', rule_id=version, rules=rules,
                    risk_usd=str(Fraction(rules['risk_cents'],100)),
                    minimum_ev=str(Fraction(rules['minimum_ev_bps'],10000)),
                    odds=[rules['min_odds'],rules['max_odds']], main_minutes=rules['main_minutes'],
                    alternate_minutes=rules['alternate_minutes'], stop_minutes=rules['stop_minutes'])
            created = db.execute('INSERT INTO public.availability_run(id,settings) VALUES (%s,%s) RETURNING started_at',
                                 (run, Jsonb(settings))).fetchone()
            if action in ('start_markets', 'start_reviewer'):
                if action == 'start_reviewer' and version != '0':
                    db.execute('UPDATE public.availability_run SET current_rule_id=%s WHERE id=%s', (version, run))
                from .market_delivery import start
                start(db, run, created['started_at'])
        elif action == 'stop' and active:
            run = prior['id']
            db.execute('UPDATE public.availability_run SET stopped_at=clock_timestamp() WHERE id=%s', (run,))
            db.execute("""UPDATE public.availability_observation SET disposition='stopped',
                persisted_at=clock_timestamp(),result=COALESCE(result,'{}') || jsonb_build_object('reason','owner_stop')
                WHERE run_id=%s AND disposition IN ('pending','checking')""", (run,))
            verified_paper.stop(db, run)
        else:
            raise SelectionError('This study is already in the requested state.')
        db.execute("SELECT pg_notify('predict_availability','control')")
        return dict(run_id=run, running=action != 'stop')


def active_run(db):
    # Never hold a control lock over HTTP.
    return db.execute("""SELECT id,started_at,stopped_at,pressure,settings->>'version' IN ('markets-1','markets-2') AS markets,
        settings->'alternate_odds_limit' AS alternate_odds_limit,settings->>'paper_policy' AS paper_policy,
        settings->>'retry_policy' AS retry_policy FROM public.availability_run
        WHERE stopped_at IS NULL""").fetchone()


def gap(db, run, venue, reason, *, count=0, since=None):
    db.execute("""INSERT INTO public.availability_gap AS g(run_id,venue,reason,started_at,missed)
        VALUES (%s,%s,%s,COALESCE(%s,clock_timestamp()),%s)
        ON CONFLICT(run_id,venue,reason) WHERE ended_at IS NULL
        DO UPDATE SET missed=g.missed+excluded.missed""", (run['id'], venue, reason, since, count))


def health(db, at):
    from .native_trading_dashboard import _reference_health

    runtime = db.execute("SELECT global_stopped,paused_sources FROM public.data_runtime WHERE singleton").fetchone()
    pauses = {r['source']: r['paused_at'] for r in db.execute(LATEST_HTTP_PAUSES_SQL)}
    paused = set(runtime['paused_sources'] if runtime else ())
    if runtime and runtime['global_stopped']:
        paused.update(VENUES)
    return paused, pauses, _reference_health(db, at)


def rejected(sgo, payload):
    from .native_trading_eligibility import rejected_reference

    return rejected_reference(sgo, (payload.get('game_link') or {}).get('sgo_event_id'),
                              (payload.get('row') or {}).get('reference_checked_at'))


def unavailable(payload, at, controls, *, check_strategy=True):
    row, book = payload['row'], payload['book']
    paused, pauses, sgo = controls
    venue = book['venue']
    if venue in paused or 'sportsgameodds' in paused:
        return 'source_paused'
    if venue in pauses and stamp(book['received_at']) <= pauses[venue]:
        return 'pre_pause_receipt'
    if rejected(sgo, payload) or sgo['interrupted'] or (sgo['through'] and (not row.get('reference_checked_at')
            or stamp(row['reference_checked_at']) <= sgo['through'])):
        return 'reference_interrupted'
    if book.get('reason') or book.get('continuity_lost_at'):
        return book.get('reason') or 'continuity_lost'
    if (not row.get('calculation_until') or at >= stamp(row['calculation_until'])
            or at >= stamp(row['kickoff'])):
        return row['calculation'].get('reason') or 'expired'
    if not payload.get('reference') or payload['game_link']['status'] != 'matched':
        return 'reference_missing'
    if not (payload.get('fee_mode') or {}).get('enabled'):
        return 'fees_disabled'
    if check_strategy and not row['liquidity'].get('qualifies'):
        return row['calculation'].get('reason') or 'outside_rule'
    return None


def terms(payload):
    row = payload['row']
    price = row['posted']['native_price_probability']
    size = payload['book']['levels'][0].get('quantity')
    depth = row['liquidity']
    return dict(price=str(Fraction(price)), quantity=None if size is None else str(Fraction(size)),
                probability=str(Fraction(payload['reference']['probability'])),
                economics=[depth.get(k) for k in ('modeled_native_quantity', 'modeled_fee_usd',
                    'modeled_stake_usd', 'modeled_win_profit_usd', 'modeled_net_ev', 'fee_model')])


def interrupted_images(db, payloads, at):
    from .native_trading_dashboard import _stream_interrupted

    images = [dict(pos=i, venue=p['book']['venue'], received=p['book']['received_at'],
                   subscription=(p['book'].get('receipts') or [{}])[0].get('subscription_id'),
                   source=(p['book'].get('receipts') or [{}])[0].get('source'))
              for i, p in enumerate(payloads)]
    if not any(image['source'] for image in images):
        return set()
    return {r['pos'] for r in db.execute(f"""SELECT i.pos FROM jsonb_to_recordset(%s) AS i(
        pos int,venue text,received timestamptz,source text,subscription text)
        WHERE {_stream_interrupted('i.source', 'i.venue', 'i.received', subscription='i.subscription', at='%s')}""",
                                        (Jsonb(images), at))}


def _identity(payload, controls, prior, at):
    row, book = payload['row'], payload['book']
    selection = hashed([row['id'], row['bet_id'], row['native_source'], row['canonical_game_id'],
                        payload['game_link']['sgo_event_id'], book['contract']['settlement']])
    # A quick pause/resume or fee override can fall entirely between
    # checks. Its persistent control generation still ends the episode.
    pause = controls[1].get(row['venue'])
    authority = [payload['fee_mode']['revision'], pause.isoformat() if pause else None,
                 str(controls[2]['through'])]
    expiry = min(stamp(row['calculation_until']), stamp(row['kickoff']))
    same = (prior is not None and prior['selection_id'] == selection and prior['valid_until'] > at
            and (prior['terms'] or {}).get('authority') == authority)
    return selection, authority, expiry, same


def _end_episode(db, run, prior, payload, reason, controls, at, *, interrupted):
    """Retain only the first measured crossing until this selection qualifies again."""
    prior_terms = prior['terms'] or {}
    if not prior['episode'] and 'below_threshold_at' not in prior_terms:
        return
    expiry = prior['valid_until']
    ev = (payload['row'].get('liquidity') or {}).get('modeled_net_ev')
    below = False
    if not interrupted and reason == 'outside_rule' and ev is not None and rounded_ev(ev) < MINIMUM_EV:
        _, _, expiry, below = _identity(payload, controls, prior, at)
    if below:
        if prior['episode']:
            # Use the same clock as observation.detected_at. One publication
            # batch may contain multiple crossings with the same source time.
            detected = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
            prior_terms['below_threshold_at'] = detected.astimezone(timezone.utc).isoformat()
        elif expiry == prior['valid_until']:
            return
    else:
        prior_terms.pop('below_threshold_at', None)
    db.execute("""UPDATE public.availability_head SET episode=NULL,ended_reason=%s,terms=%s,valid_until=%s
        WHERE run_id=%s AND offer_id=%s""",
        (reason, Jsonb(prior_terms), expiry, run['id'], payload['row']['id']))
    prior.update(episode=None, ended_reason=reason, terms=prior_terms, valid_until=expiry)


def capture(db, run, payloads, at, *, recovering=False):
    """Called before commit, while the existing publication fence orders writers."""
    if not run or not payloads or run.get('paper_policy') == main_first.POLICY:
        return
    from app.collection.release_drain import admitting
    if not admitting(db):
        gap(db, run, 'all', 'capture_release_drain')
        return
    at = stamp(at)
    from app.collection.current_storage_policy import require_sql_runway
    from app.collection.odds_http import BudgetStop

    controls = health(db, at)
    interrupted = interrupted_images(db, payloads, at)
    pressure = run['pressure']
    reserved = False
    previous = {r['offer_id']: r for r in db.execute("""SELECT * FROM public.availability_head
        WHERE run_id=%s AND offer_id=ANY(%s)""", (run['id'], [p['row']['id'] for p in payloads]))}
    for pos, payload in enumerate(payloads):
        row, book = payload['row'], payload['book']
        cid, venue = row['id'], row['venue']
        if venue not in VENUES or stamp(book['received_at']) < run['started_at']:
            continue
        prior = previous.get(cid)
        reason = 'stream_interrupted' if pos in interrupted else unavailable(payload, at, controls)
        if reason:
            if prior:
                _end_episode(db, run, prior, payload, reason, controls, at, interrupted=recovering or pressure)
            continue
        selection, authority, expiry, same = _identity(payload, controls, prior, at)
        material = terms(payload)
        material['authority'] = authority
        continuous = same and prior['episode']
        if continuous and prior['terms'] == material:
            if prior['valid_until'] != expiry:
                db.execute("""UPDATE public.availability_head SET valid_until=%s
                    WHERE run_id=%s AND offer_id=%s""", (expiry, run['id'], cid))
                prior['valid_until'] = expiry
            continue
        if not reserved and not pressure:
            # Check the whole batch even if the periodic supervisor is down.
            try:
                require_sql_runway(db, sum(len(encoded(item)) for item in payloads))
                reserved = True
            except (BudgetStop, ValueError):
                pressure = True
        if pressure:
            if prior and not prior['episode']:
                _end_episode(db, run, prior, payload, 'storage_pressure', controls, at, interrupted=True)
            gap(db, run, venue, 'storage_pressure', count=1)
            continue
        if continuous:
            change = '+'.join(k for k in material if material[k] != prior['terms'][k])
            episode = prior['episode']
        else:
            change = 'initial' if not prior else 'reentry:' + (prior['ended_reason'] or 'expiry_identity_or_control')
            episode = uuid4()
        revision = row['revision']
        db.execute("""INSERT INTO public.availability_head AS h
            (run_id,offer_id,selection_id,venue,episode,terms,valid_until,revision)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(run_id,offer_id) DO UPDATE SET selection_id=excluded.selection_id,
            episode=excluded.episode,terms=excluded.terms,valid_until=excluded.valid_until,
            revision=excluded.revision,ended_reason=NULL""",
            (run['id'], cid, selection, venue, episode, Jsonb(material), expiry, revision))
        previous[cid] = dict(episode=episode, selection_id=selection, valid_until=expiry,
                             terms=material, ended_reason=None)
        original = {k: payload.get(k) for k in ('version','row','record','book','reference','game_link',
                                                 'fee_mode','reference_delivery_revision','sgo_delivery')}
        # The active run spans multiple rule sets. Pin the rule to each
        # detection without reclassifying a single historical observation.
        original['verification'] = 'combined'
        if same and not continuous and not recovering and (below_at := prior['terms'].get('below_threshold_at')):
            # A pause or missing feed can hide an earlier return. Even a closed
            # gap invalidates the interval if it overlaps the measured drop.
            if not db.execute("""SELECT 1 FROM public.availability_gap
                WHERE run_id=%s AND venue IN ('all',%s) AND (ended_at IS NULL OR ended_at>=%s) LIMIT 1""",
                (run['id'], venue, stamp(below_at))).fetchone():
                original['below_threshold_at'] = below_at
        identity = db.execute("""INSERT INTO public.availability_observation
            (run_id,selection_id,episode,venue,revision,original,change_reason,deadline)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (run['id'], selection, episode, venue, revision, Jsonb(original), change, expiry)).fetchone()['id']
        skip = None
        if run.get('paper_policy') == verified_paper.POLICY:
            skip = verified_paper.enroll(db, run, row, identity)
        if recovering or skip:
            # Recovery cannot recreate a contemporaneous order book. A recovered
            # first full-size pick still consumes its attempt, even after restart.
            db.execute("""UPDATE public.availability_observation SET disposition=%s,
                persisted_at=clock_timestamp(),result=%s WHERE id=%s""",
                ('inconclusive' if skip else 'interrupted',
                 Jsonb(dict(reason=skip or 'recovered_after_gap', timely=False)), identity))
        else:
            db.execute("SELECT pg_notify('predict_availability',%s)", (venue,))


def current_reference(db, original, at, *, anchors=None, cache=None):
    """Use admitted exact SGO witnesses, including updates awaiting board projection."""
    from app.collection.native_trading_identity import link
    from app.collection.sgo_capabilities import CURRENT_BOOKS
    from . import native_trading as trading

    record = original['record']
    old = original['game_link']
    game = link(record['event'], trading.anchors(db, at) if anchors is None else anchors, prior=old)
    if game.get('status') != 'matched' or any(game.get(k) != old.get(k) for k in
            ('canonical_game_id', 'sgo_event_id', 'native_start', 'sgo_start', 'roles')):
        return None, None, 'occurrence_changed'
    eid = game['sgo_event_id']
    cache = {} if cache is None else cache
    if eid not in cache:
        rows = trading.read_event(db, eid, bookmakers=CURRENT_BOOKS.union(trading.math.BEST_BOOKS),
                                  dashboard=True)
        cache[eid] = trading.reference_inputs(eid, rows, at, kickoff=stamp(game['sgo_start']))
    return trading.reference(record, game, cache[eid], at=at)


def capture_references(db, run, scope, generation, *, at, received_at, receipt_id):
    """Freeze fair-only changes before the ordinary deferred queue can coalesce them."""
    from . import native_trading as trading
    from .native_trading_sgo_publication import OFFER_LINE

    at = stamp(at)
    db.execute('SELECT pg_advisory_xact_lock(%s)', (trading.PUBLICATION_LOCK,))
    heads = db.execute(f"""SELECT o.id,o.snapshot_id,o.record,o.game_link,o.book
        FROM jsonb_each(%s::jsonb) t JOIN public.native_trading_offer o
          ON o.game_link->>'sgo_event_id'=t.key
        JOIN public.native_trading_reference_pending p ON p.event_id=t.key AND p.revision=%s
        WHERE o.active AND o.venue=ANY(%s) AND o.starts_at>%s
          AND o.game_link->>'status'='matched' AND (o.book->>'received_at')::timestamptz>=%s
          AND (t.value='null'::jsonb OR t.value ? (o.family||':'||({OFFER_LINE})))
        ORDER BY o.id""", (Jsonb(scope), generation, list(VENUES), at, run['started_at'])).fetchall()
    if not heads:
        return
    games, cache, mode = trading.anchors(db, at), {}, fee_mode.read(db)
    projections = []
    for head in heads:
        ref, until, reason = current_reference(db, head, at, anchors=games, cache=cache)
        payload = trading.projection(head['record'], head['book'], head['game_link'], ref, until, reason,
                                     at=at, fee_mode=mode)
        payload['reference_delivery_revision'] = generation
        payload['sgo_delivery'] = dict(received_at=stamp(received_at).isoformat(), receipt_id=receipt_id,
                                       native_revision=head['snapshot_id'])
        payload['row']['revision'] = hashed([head['snapshot_id'], generation, mode, payload['version']])
        projections.append(payload)
    capture(db, run, projections, at)


def guarded_capture(db, operation, *args, **kwargs):
    """Do not let study storage or evidence failures roll back ordinary publication."""
    import psycopg

    run = active_run(db)
    # The main-first worker reads one committed game across venues. Never
    # feed the legacy per-change journal (including the SGO publication hook).
    if not run or run['paper_policy'] == main_first.POLICY:
        return
    try:
        with db.transaction():
            operation(db, run, *args, **kwargs)
    except (ArithmeticError, AttributeError, IndexError, TypeError, KeyError, ValueError, psycopg.Error) as error:
        # Never copy exception text or provider payloads into the report.
        # A failed batch counts inputs, not distinct qualifying changes.
        # Recovery may also find some of them. The missed count is unknown.
        gap(db, run, 'all', 'capture_' + type(error).__name__)


def reconcile(db, *, at=None):
    """Compare post-Start working heads to the ledger after a capture failure."""
    from .native_trading import PUBLICATION_BATCH, PUBLICATION_LOCK
    from .native_trading_dashboard import _reference_publication_reason

    with db.transaction():
        if not db.execute("""SELECT 1 FROM public.availability_gap g
                JOIN public.availability_run r ON r.id=g.run_id
                WHERE r.stopped_at IS NULL AND NOT r.pressure AND g.ended_at IS NULL
                  AND r.settings->>'paper_policy' IS DISTINCT FROM 'main-first-v1'
                  AND left(g.reason,8)='capture_' LIMIT 1""").fetchone():
            return
        if not db.execute('SELECT pg_try_advisory_xact_lock(%s) AS held',
                          (PUBLICATION_LOCK,)).fetchone()['held']:
            return
        run = active_run(db)
        if not run:
            return
        at = at or db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
        mode = fee_mode.read(db)
        with db.cursor(name='availability_recovery') as cursor:
            cursor.execute(f"""SELECT s.payload,{_reference_publication_reason()} AS pending
                FROM public.native_trading_offer o JOIN public.native_trading_snapshot s ON s.id=o.snapshot_id
                WHERE o.venue=ANY(%s) AND o.starts_at>%s AND (o.book->>'received_at')::timestamptz>=%s
                ORDER BY o.id""", (list(VENUES), at, run['started_at']))
            while rows := cursor.fetchmany(PUBLICATION_BATCH):
                candidates = [r['payload'] for r in rows if not r['pending'] and r['payload']['fee_mode'] == mode]
                capture(db, run, candidates, at, recovering=True)
        db.execute("""UPDATE public.availability_gap SET ended_at=clock_timestamp()
            WHERE run_id=%s AND venue='all' AND left(reason,8)='capture_' AND ended_at IS NULL""",
            (run['id'],))
