"""Opt-in paired publication replay. Run via scripts/ci/postgres.py on a disposable cluster.

See docs/markets-publication.md for the workload and measurement boundaries.
"""

from collections import Counter
from contextlib import ExitStack, contextmanager
from datetime import timedelta
from email.utils import format_datetime
from io import BytesIO
import json
from math import ceil
import os
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from zipfile import ZipFile
import zlib

from app.collection.sportsgameodds_adapter import parse_page
from app.collection.sportsgameodds_current_rows import current_rows
from app.research import availability_report
from app.storage import availability, market_delivery, native_trading
from app.storage.current_rows import CurrentRowStore
from app.storage.sportsgameodds_reference import prepare_page, upsert_rows
from tests.availability_fixture import legacy_control
from tests.main_first_fixture import detection, now
from tests.pregame_fixture import PregameFixture
from tests.test_availability_sportsbook import body

SIZES = (1, 4, 10, 20, 27, 30, 50)


def _elapsed(start):
    return 1000 * (perf_counter() - start)


def _percentiles(samples):
    values = sorted(samples)
    return [round(values[ceil(p * len(values)) - 1], 3) for p in (.5, .95, .99)]


def _seed(db, base, count):
    books = []
    for i in range(count):
        kickoff = base + timedelta(minutes=10 + i)
        prices = {v: ('-110', '-110') for v in ('fanduel', 'draftkings', 'prophetx')}
        data = json.loads(body(base, kickoff=kickoff, event_id=f'game-{i}', prices=prices))
        for odd in data['data'][0]['odds'].values():
            for book in odd['byBookmaker'].values():
                book.update(lastUpdatedAt=base.isoformat(), overUnder='7.5', altLines=[])
        page = parse_page(json.dumps(data).encode(), base.isoformat())
        upsert_rows(db, prepare_page(page))
        CurrentRowStore(db).upsert_records(current_rows(page, page.receipt_sha256)[0], now=base.isoformat())
        frozen = detection(base)
        book, record = frozen['book'], frozen['record']
        event, market = f'KXNBATOTAL-TEST-{i}', f'KXNBATOTAL-TEST-{i}-HOME'
        record['event'].update(id=event, occurrence_id=event, scheduled_start=kickoff.isoformat())
        record['quote']['source'].update(native_event_id=event, native_market_id=market)
        book['contract']['starts_at'] = kickoff.isoformat()
        books.append(dict(book, _record=record, event_id=event, market_id=market, route=market))
    return books


@contextmanager
def _profile(db):
    """Inclusive wall clocks. Keep overlapping component totals separate."""
    with ExitStack() as stack:
        times, calls = Counter(), Counter()

        def monitor(owner, name):
            original = getattr(owner, name, None)
            if original is None:
                return

            def timed(*args, **kwargs):
                key = name
                if name == 'execute':
                    sql = str(args[1])
                    if 'pg_advisory' in sql:
                        key = 'advisory'
                    elif 'market_delivery' in sql and sql.lstrip().startswith(('INSERT', 'UPDATE', 'WITH')):
                        key = 'writes'
                    else:
                        return original(*args, **kwargs)
                start = perf_counter()
                result = original(*args, **kwargs)
                times[key] += _elapsed(start)
                calls[key] += 1
                return result

            stack.enter_context(patch.object(owner, name, timed))

        for name in ('exchange', '_batch', '_matching_rows', '_reasons', '_append', '_capacity', '_pack', '_compress'):
            monitor(market_delivery, name)
        for name in ('require_sql_runway', 'sql_usage', 'prepare_sql_append', '_read_usage'):
            monitor(market_delivery.storage, name)
        for name in ('read_event', 'reference_inputs'):
            monitor(native_trading, name)
        monitor(zlib, 'compress')
        monitor(type(db), 'execute')
        yield times, calls


def _physical(db):
    return db.execute("""SELECT sum(pg_total_relation_size(oid))::bigint n
        FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind='r' AND
        (relname LIKE 'market_delivery%' OR relname IN ('market_grade_history','market_opportunity_revision'))"""
    ).fetchone()['n']


def _readback(db, rid, expected):
    pages, exports = [], []
    for _ in range(3):
        start = perf_counter()
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            report = availability_report.read(db, run_id=rid)
        pages.append(_elapsed(start))
        start = perf_counter()
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            result = availability_report.snapshot(db, rid, cut=report['market_opportunities']['cut'])
        exports.append(_elapsed(start))
        with ZipFile(BytesIO(result)) as archive:
            counts = json.loads(archive.read('manifest.json'))['file_counts']
            assert counts['intervals.csv'] == counts['revisions.csv'] == expected
    return dict(pages=pages, exports=exports, zipbytes=len(result))


def _publish(db, base, books):
    bursts, receipts, waits, locks, capture = [], [], [], [], []
    with _profile(db) as (profile, calls):
        for tick in range(12):
            at = base + timedelta(seconds=tick)
            batch = [dict(b, sequence=100 + tick, source_at=at.isoformat(), received_at=at.isoformat(),
                          valid_until=(at + timedelta(seconds=30)).isoformat(),
                          levels=[dict(price='.66' if tick % 2 else '.42', quantity='50')],
                          receipts=[dict(status=200, received_at=at.isoformat(),
                                         date=format_datetime(at, usegmt=True))])
                     for b in books]
            before_capture = profile['exchange']
            started = perf_counter()
            for offset in range(0, len(batch), 24):
                submitted = dict(enumerate(batch[offset:offset + 24]))
                previous = profile['advisory']
                waits.extend([_elapsed(started)] * len(submitted))
                result = native_trading.publish(db, submitted, at=at)
                committed = perf_counter()
                assert result['published'] == len(submitted)
                if not tick and not offset:
                    first_commit = committed
                receipts.extend([(committed - started) * 1000] * len(submitted))
                locks.append(profile['advisory'] - previous)
            bursts.append(receipts[-1])
            capture.append(profile['exchange'] - before_capture)
    return at, first_commit, dict(trials=bursts, bursts=len(bursts), burst_ms=_percentiles(bursts),
                                  receipt_ms=receipts, wait_ms=waits, lock_ms=locks, capture_ms=capture,
                                  costs=profile, calls=calls)


def _trial(db, base, books, active, full):
    db.execute("TRUNCATE availability_run,native_trading_offer,native_trading_snapshot CASCADE")
    initial = _physical(db)
    if active:
        legacy_control(db, 'start_markets', None)
        run = availability.active_run(db)
    at, first_commit, sample = _publish(db, base, books)
    heads = db.execute("SELECT id,snapshot_id FROM native_trading_offer ORDER BY id").fetchall()
    queue = db.execute("SELECT sum(octet_length(witness)) n, count(*) packets FROM market_delivery").fetchone()
    sample.update(games=len(books), active=active, queued_bytes=queue['n'] or 0, packets=queue['packets'],
                  packet=_physical(db) - initial, drain_ms=0)
    if active:
        assert queue['packets'] == 12 * ceil(len(books) / 24)
        sample['oldest_ms'] = _elapsed(first_commit)
        start = perf_counter()
        for _ in range(8):
            if market_delivery.drain(db, run, at):
                break
        assert not market_delivery.pending(db, run['id'])
        assert not market_delivery.blocked(db, run['id'])
        revisions = db.execute("""SELECT offer_id, count(*) AS n, count(DISTINCT opportunity_id) AS intervals
            FROM market_opportunity_revision GROUP BY offer_id""").fetchall()
        assert len(revisions) == len(books)
        assert all(row['n'] == row['intervals'] == 6 for row in revisions)
        sample['drain_ms'] = _elapsed(start)
        if full:
            sample.update(_readback(db, str(run['id']), 6 * len(books)))
    else:
        assert queue['packets'] == 0
    sample['growth'] = _physical(db) - initial
    return sample, heads


def replay(db, *, full=False, reverse=False):
    sizes = SIZES if full else (4, 27)
    base = now()
    books = _seed(db, base, max(sizes))
    samples = []
    for size in (reversed(sizes) if reverse else sizes):
        comparison = []
        for active in (reverse, not reverse):
            sample, heads = _trial(db, base, books[:size], active, full)
            samples.append(dict(sample, rotated=reverse))
            comparison.append(heads)
        assert comparison[0] == comparison[1]
    if root := os.environ.get('PREDICT_CI_REPORT_ROOT'):
        filename = 'markets-delivery-reverse.json' if reverse else 'markets-delivery.json'
        (Path(root) / filename).write_text(json.dumps(samples, indent=2))


class PublicationBenchmark(PregameFixture):
    async def test_ascending(self):
        with self.connect() as db:
            replay(db, full=True)

    async def test_descending(self):
        with self.connect() as db:
            replay(db, full=True, reverse=True)
