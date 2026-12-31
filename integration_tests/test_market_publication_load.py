"""Mixed paper load on the disposable SQL lane. PREDICT_MARKETS_MIXED=1 runs both rotations."""
import asyncio
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import csv
from datetime import timedelta
from email.utils import format_datetime
from fractions import Fraction as F
from io import BytesIO, TextIOWrapper
import json
from math import ceil
import os
from threading import Event
from time import perf_counter, thread_time
from types import SimpleNamespace
from zipfile import ZipFile

import httpx

from app.storage import paper_control
from app.collection import availability_worker as worker
from app.collection.current_policy import DEFAULT
from app.collection.native_trading import NativeTrading, READ_SECONDS
from app.collection.sportsgameodds_adapter import parse_page
from app.collection.sportsgameodds_current_rows import current_rows
from app.research import availability_report
from app.storage import availability, availability_jobs, market_delivery, market_opportunities, native_trading, verified_paper
from app.storage.current_rows import CurrentRowStore, contract_id
from app.storage.native_trading_dashboard import current_offers
from app.storage.native_trading_sgo_publication import queue_page
from app.storage.sportsgameodds_reference import prepare_page, upsert_rows
from app.storage.store import stamp
from integration_tests.test_main_contention import K, P, add_poly, sports
from scripts.reconcile_market_opportunities import check_reviewer, reconcile
from tests.availability_fixture import legacy_control
from tests.latest_board_fixture import LatestBoardFixture
from tests.main_first_fixture import now, publish, transport
from tests.test_availability_sportsbook import body


def references(db, starts, *, changed):
    at = now()
    events = []
    for event, start in starts.items():
        prices = {key: ('-110', '-110') for key in ('draftkings', 'fanduel', 'prophetx')}
        item = json.loads(body(at, event_id=event, kickoff=start, prices=prices))['data'][0]
        for side in item['odds'].values():
            odds = ('-150' if side['sideID'] == 'over' else '+150') if changed else '-110'
            for book in side['byBookmaker'].values():
                book.update(odds=odds, lastUpdatedAt=at.isoformat(), overUnder='7.5', altLines=[])
        events.append(item)
    page = parse_page(json.dumps(dict(success=True, data=events)).encode(), at.isoformat())
    changes = []
    with db.transaction():
        upsert_rows(db, prepare_page(page), dashboard_changes=changes)
        if changed:
            queue_page(db, [row for row, _ in changes], received_at=at, receipt_sha256=page.receipt_sha256)
        else:
            CurrentRowStore(db).upsert_records(current_rows(page, page.receipt_sha256)[0], now=at.isoformat())


def slate(db, starts):
    result = []
    templates = db.execute("SELECT venue,book,record FROM native_trading_offer ORDER BY venue").fetchall()
    assert len(templates) == 2
    for i, (game, start) in enumerate(starts.items()):
        for template in templates:
            venue = template['venue']
            book, record = deepcopy(template['book']), deepcopy(template['record'])
            if i:
                event, market = (f'KXNBATOTAL-MIX-{i}', f'KXNBATOTAL-MIX-{i}-HOME') if venue == K else (
                    str(i+4), str(i+123))
                record['event'].update(id=event, occurrence_id=event, scheduled_start=start.isoformat())
                record['quote']['source'].update(native_event_id=event, native_market_id=market)
                book['contract']['starts_at'] = start.isoformat()
                book.update(event_id=event, market_id=market, route=market)
            result.append((game, dict(book, _record=record)))
    return result


def burst(writer, books, tick, price, at):
    samples, locks, traces = [], [], []
    venue = books[0][1]['venue']
    levels = [dict(price=f'0.{price+i}', quantity=str(80+i)) for i in range(24)]
    for offset in range(0, len(books), 24):
        batch = books[offset:offset+24]
        payload = {i:dict(book, sequence=200+tick, received_at=at.isoformat(), source_at=at.isoformat(),
                         levels=levels, valid_until=(at+timedelta(seconds=30)).isoformat(),
                         receipts=[dict(status=200, received_at=at.isoformat(), date=format_datetime(at,usegmt=True))])
                   for i, (_, book) in enumerate(batch)}
        timing = {}
        cpu = thread_time()
        retry_ms = retry_lock_ms = 0
        try:
            result = writer.write(payload, exchange=venue, timing=timing)
        except native_trading.ExclusivePublicationRequired:
            # As in the collector, a new game needs a fresh exclusive transaction.
            retry_lock_ms = timing['publication_lock_ms']
            locks.append(retry_lock_ms)
            retry_ms = (now()-stamp(timing['writer_started_at'])).total_seconds()*1000
            timing = {}
            result = writer.write({k:dict(v,_retry_publication=True) for k,v in payload.items()},timing=timing)
        assert result.get('published') == len(batch), result.get('reason')
        locks.append(timing['publication_lock_ms'])
        elapsed = (stamp(timing['commit_observed_by'])-at).total_seconds()*1000
        # Queue includes preceding chunks on this lane. Report each physical
        # commit once. Projection contains matching and snapshot writes.
        start = (stamp(timing['writer_started_at'])-at).total_seconds()*1000
        traces.append(dict(venue=venue, tick=tick, offset=offset, size=len(batch),
                           generation_reads=timing['generation_reads'],
                           queue_ms=round(start-retry_ms, 3), retry_ms=round(retry_ms, 3), retry_lock_ms=retry_lock_ms,
                           cpu_ms=round(1000*(thread_time()-cpu), 3), receipt_ms=round(elapsed, 3),
                           **{k:v for k,v in timing.items() if k.endswith('_ms')}))
        samples.extend((elapsed, game, venue) for game, _ in batch)
    return samples, locks, traces


def pending_causes(db, causes):
    """Freeze ingress ordinals before recovery. Never take expected causes from a revision."""
    for packet in db.execute('SELECT id,source,offers,accepted_at FROM market_delivery ORDER BY id'):
        for i,offer in enumerate(packet['offers']):
            causes[offer].append((f"{packet['source']}:{packet['id']}:{i}",packet['accepted_at'].isoformat()))


def retained(db):
    return db.execute("""SELECT sum(pg_total_relation_size(oid))::bigint n FROM pg_class
        WHERE relkind='r' AND relnamespace='public'::regnamespace AND relname LIKE 'market_%'""").fetchone()['n']


def pct(samples):
    ordered = sorted(samples)
    return [round(ordered[ceil(len(samples)*p/100)-1], 2) for p in (50,95,99)]


def audit(db, run, books, causes):
    """Compare each venue with the authored ladder, including re-entry after the 66-cent exit."""
    with db.transaction():
        report = availability_report.read(db, run_id=run)['market_opportunities']
        packet = availability_report.snapshot(db, run, cut=report['cut'])
    with ZipFile(BytesIO(packet)) as archive:
        def rows(name):
            with archive.open(name+'.csv') as stream, TextIOWrapper(stream, encoding='utf-8', newline='') as reader:
                return list(csv.DictReader(reader))
        if report['versions']:
            sources = {o['id']:o for o in db.execute('SELECT id,canonical_game_id,venue FROM native_trading_offer')}
            check_reviewer(lambda file: rows(file.removesuffix('.csv')), rows('revisions'), rows('opportunities'),
                {(offer,cause):dict(observed_at=at, game=sources[offer]['canonical_game_id'],
                                    venue=sources[offer]['venue'])
                 for offer,entries in causes.items() for cause,at in entries})
        intervals, revisions, attempts = [rows(name) for name in ('intervals','revisions','opportunities')]
    by_game = defaultdict(list)
    for row in revisions:
        original = json.loads(row['original'])
        by_game[original['game_link']['sgo_event_id'], original['book']['venue']].append(row)
    ids = {(game,book['venue']):contract_id(book['_record']) for game,book in books}
    assert by_game.keys() == ids.keys()
    counts, complete = {}, {}
    for (game, venue), records in sorted(by_game.items()):
        # Zero-fee K, or first hundredth-contract PMUS quantity returning $25 net
        # after nearest-cent rounding of 0.11 * q * price * (1-price).
        quantity, debit = (F(1),F('.42')) if venue == K else (F('45.19'),F('20.1898'))
        half = (quantity/2-debit)/debit
        moved = (quantity*F(3,5)-debit)/debit
        expected = [('exchange', half), ('sportsbook', moved), ('exchange', moved)]
        if game == 'game':
            initial = F(1,24) if venue == K else F('46.92')/2/F('21.9148')-1
            expected.insert(0, ('start', initial))
        assert len(records) == len(expected), (game, venue, [r['cause'] for r in records])
        proof = {}
        offer = ids[game,venue]
        arrivals = [c for c,_ in causes[offer]]
        # The 66-cent observation before re-entry closes an interval without creating a revision.
        assert len(arrivals) == len(expected)+1 and arrivals[-2].startswith('exchange:')
        arrivals = arrivals[:-2] + arrivals[-1:]
        for i,(row,(source,ev)) in enumerate(zip(records, expected)):
            assert row['offer_id'] == offer and row['cause'].split(':')[0] == source
            key = (offer, arrivals[i])
            if not i or i == len(expected)-1:
                origin = key
            proof[key] = origin, ev, True
        complete.update(proof)
        selected = [a for a in attempts if a['offer_id'] == offer]
        result = reconcile(proof, [r for r in intervals if r['offer_id']==offer], records, selected)
        assert not result['missing'] and not result['unsupported'], result
        counts[f'{game}/{venue}'] = [list(r.values()) for r in result['metrics'].values()]
    assert len(attempts) == 2 and sum(a['paper_status']=='filled' for a in attempts) == 1, [
        (a['venue'], a['disposition'], a['paper_status'], a['paper_reason']) for a in attempts]
    clocks = {}
    observed = {r['id']:stamp(r['observed_at']) for r in revisions}
    for a in attempts:
        def lag(key):
            return round(1000*(stamp(a[key])-stamp(a['committed_at'])).total_seconds(), 2)
        wait = stamp(a['committed_at'])-observed[a['market_revision_id']]
        clocks[a['venue']] = dict(wait_ms=round(1000*wait.total_seconds(), 2),
                                  both_ms=max(lag('exchange_sent_at'), lag('sportsbook_requested_at')),
                                  exchange_ms=lag('exchange_sent_at'), sports_ms=lag('sportsbook_requested_at'),
                                  exchange_response_ms=lag('exchange_response_at'),
                                  sports_response_ms=lag('sportsbook_received_at'),
                                  save_ms=round(lag('persisted_at')-max(lag('exchange_response_at'),
                                                                         lag('sportsbook_received_at')), 2),
                                  verdict_ms=lag('persisted_at'),
                                  execution_ms=lag('paper_finished_at')-lag('persisted_at') if a['paper_status']=='filled' else None)
    overall = reconcile(complete, intervals, revisions, attempts)
    assert not overall['missing'] and not overall['unsupported']
    totals = overall['metrics']
    assert all(totals[name] == value for name,value in report['metrics'].items()
               if name != 'discovery_completeness')
    n = 2*len(books)
    expected_counts = dict(discovery_completeness=[n,n], verification_coverage=[2,n],
                           purchase_range_verification_coverage=[2,n],
                           verification_conclusiveness=[2,2], execution_success=[1,1])
    assert {key:[r['numerator'],r['denominator']] for key,r in totals.items()} == expected_counts
    return dict(clocks=clocks, metrics=expected_counts, by_game=counts)


class MarketPublicationLoad(LatestBoardFixture):
    async def asyncSetUp(self):
        # Each arm seeds its own synthetic source schedule.
        pass

    def read_boards(self, stop, ready):
        times = []
        with self.connect() as db:
            while not stop.is_set():
                before = perf_counter()
                with db.transaction():
                    db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                    current_offers(db, at=now())
                times.append(1000*(perf_counter()-before))
                ready.set()
                stop.wait(.03)
        return times

    async def traffic(self, db, pool, writer, books, games, handler, run):
        """Ordinary book probes share the physical limiter and budget with the comparison."""
        sent, margin, samples, locks, elapsed, traces = [], [], [], [], [], []

        def route(request):
            if request.url.host == 'example.invalid':
                sent.append(request.url.path)
                return httpx.Response(200, json={})
            return handler(request)

        async def ordinary():
            deadline = now()+timedelta(seconds=READ_SECONDS)
            reads = await asyncio.gather(*(native._read(v, 'https://example.invalid/'+v+suffix, deadline)
                for v,suffix in [(K,'/orderbooks'),(P,'/book')]))
            for _,evidence,reason in reads:
                assert not reason, reason
                margin.append((deadline-stamp(evidence['received_at'])).total_seconds())

        async def check(background):
            if run:
                await sports(db, native)
                for venue in (K,P):
                    await worker.verify(db, native, availability_jobs.claim(db,venue))
                # Saving an execution needs a nonblocking publication fence.
                # Finish the unrelated write before claiming the winner.
                await background
                if os.getenv('PREDICT_MARKETS_REVIEWER') == '1':
                    # A new alternate is a potential competitor until delivery
                    # proves otherwise. Service it before the deliberate stall.
                    assert market_opportunities.maintain(db)
                job = verified_paper.claim(db,P)
                assert job, db.execute("SELECT venue,disposition,result->>'reason' why FROM availability_observation").fetchall()
                await worker._verify_one(db,native,job)

        async def collect():
            # A nonpositive alternate can publish without superseding the main under verification.
            other = deepcopy(books[0][1])
            other['_record']['selection']['signed_line'] = other['contract']['signed_line'] = '17/2'
            other['_record']['quote']['source'].update(native_market_id='KXNBATOTAL-TEST-ALT',native_line='17/2')
            other.update(market_id='KXNBATOTAL-TEST-ALT',route='KXNBATOTAL-TEST-ALT')
            background = asyncio.wrap_future(pool.submit(burst, writer, [('game',other)], 0, 66, now()))
            await asyncio.gather(ordinary(),check(background),background)
            # Hold the consumer through all deep books, a reference-only update and pruning.
            for tick, price in enumerate([42,66,42],1):
                at = now()
                lanes = [pool.submit(burst,writer,books[lane::2],tick,price,at) for lane in range(2)]
                _, *outcomes = await asyncio.gather(ordinary(), *(asyncio.wrap_future(lane) for lane in lanes))
                wave = []
                for commits, waits, trace in outcomes:
                    traces.extend(trace)
                    wave.extend(commits)
                    locks.extend(waits)
                samples.extend(wave)
                elapsed.append(max(t for t,_,_ in wave))
                if tick == 1:
                    references(db, games, changed=True)

        async with transport(route) as native:
            await native.dashboard_call(collect(), DEFAULT)
        assert Counter(sent) == {'/kalshi/orderbooks':4, '/polymarket_us/book':4}
        return margin, samples, locks, elapsed, traces

    async def arm(self, count, enabled):
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=[])
        writer = NativeTrading(SimpleNamespace(service=service), connector=self.connect, now=now)
        with self.connect() as db, ThreadPoolExecutor(max_workers=3) as pool:
            db.execute("""TRUNCATE availability_run, ev_experiment_game, native_trading_offer,
                native_trading_snapshot, native_trading_reference_pending, native_trading_sgo_game,
                current_event, sgo_quote_revision CASCADE""")
            start = publish(db, minutes=10, alternate=False)
            handler = add_poly(db, start)
            games = {f'game-{i}': start+timedelta(minutes=i) for i in range(1,count)}
            if games:
                references(db, games, changed=False)
            games = dict(game=start, **games)
            books = slate(db,games)
            # Same source slate and offers, with the canonical identities
            # already registered. Isolate cold exclusive fallback contention.
            registered = os.getenv('PREDICT_MARKETS_REGISTERED') == '1'
            if registered:
                with db.cursor() as cursor:
                    cursor.executemany("""INSERT INTO native_trading_sgo_game(sgo_event_id,canonical_game_id)
                        VALUES (%s,%s) ON CONFLICT (sgo_event_id) DO NOTHING""",
                        [(a['event']['id'], a['canonical_game_id']) for a in native_trading.anchors(db, now())])
            before = retained(db)
            stop, ready = Event(), Event()
            readers = pool.submit(self.read_boards,stop,ready)
            causes = defaultdict(list)
            try:
                assert ready.wait(10)
                run = None
                if enabled:
                    reviewer = os.getenv('PREDICT_MARKETS_REVIEWER') == '1'
                    run = (paper_control.command(db, 'enable', None, '0') if reviewer else
                           legacy_control(db, 'start_markets', None))['run_id']
                if run:
                    pending_causes(db, causes)
                    assert market_opportunities.maintain(db)
                margin, samples, locks, elapsed, traces = await self.traffic(db,pool,writer,books,games,handler,run)
                assert native_trading.prune_snapshots(db,now()+timedelta(hours=1))['retired'] >= 4*count
            finally:
                stop.set()
            reads = readers.result()
            assert len(reads)>1
            queued = retained(db)-before
            oldest = db.execute("""SELECT EXTRACT(epoch FROM clock_timestamp()-min(accepted_at)) age
                                   FROM market_delivery""").fetchone()['age']
            if run:
                assert oldest and market_delivery.pending(db,run)
                assert db.execute("SELECT count(*) AS n FROM market_opportunity_revision").fetchone()['n'] == 2
                pending_causes(db,causes)
                active = availability.active_run(db)
                paper_control.command(db, 'stop', run)
                with db.transaction(force_rollback=True):
                    market_delivery.drain(db,active,now())
                assert market_delivery.pending(db,run)
                assert db.execute("SELECT count(*) AS n FROM market_opportunity_revision").fetchone()['n'] == 2
        result = {}
        if run:
            with self.connect() as db:
                for _ in range(100):
                    market_opportunities.maintain(db)
                    if not market_delivery.pending(db,run):
                        break
                assert not market_delivery.pending(db,run) and not market_delivery.blocked(db,run)
                result.update(audit(db,run,books,causes), drained_bytes=retained(db)-before)
        assert len(samples) == 6*count
        # Both venues start with heads for the first game. The second and
        # third waves need the new reference generation but no extra lookups.
        assert sum(t['generation_reads'] for t in traces if t['tick'] == 1) == 2 * (count - 1)
        assert all(t['generation_reads'] == 0 for t in traces if t['tick'] > 1)
        if registered:
            assert all(not t['retry_ms'] for t in traces)
        times = [entry[0] for entry in samples]
        result.update(games=count, enabled=enabled, registered=registered, traces=traces, receipt_ms=pct(times), worst=max(samples),
                      reader_ms=pct(reads), reads=len(reads), lock_ms=pct(locks),
                      commits=list(Counter(times).items()), lock_samples=locks,
                      burst_ms=elapsed, oldest_s=float(oldest or 0), queued_bytes=queued, starts=len(margin),
                      missed=sum(s<0 for s in margin), min_margin_s=min(margin),
                      offers_s=round(1000*len(samples)/sum(elapsed),2))
        print('mixed', json.dumps(result), flush=True)
        return result

    async def test_recover_with_competing_ordinary_reads_and_one_comparison(self):
        sizes = {'1': [1,4,10,20,27,30,50], 'focused': [2,30]}.get(os.getenv('PREDICT_MARKETS_MIXED'), [2])
        for reverse in range(2 if len(sizes)>1 else 1):
            for count in reversed(sizes) if reverse else sizes:
                arms = {}
                for enabled in ((True,False) if reverse else (False,True)):
                    arms[enabled] = await self.arm(count,enabled)
                assert arms[True]['starts'] == arms[False]['starts']
                assert arms[True]['missed'] <= arms[False]['missed']
