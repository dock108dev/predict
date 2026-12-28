"""Real working tables, verifier and execution paths with authored public responses."""
from dataclasses import replace
from datetime import timedelta
from email.utils import format_datetime
import json
from unittest.mock import patch

import httpx

from app.collection import availability_worker as worker
from app.collection.sportsgameodds_adapter import parse_page
from app.collection.sportsgameodds_current_rows import current_rows
from app.comparison import fee_mode
from app.storage import availability, availability_checks, availability_jobs, main_sampler, native_trading, verified_paper
from app.storage.current_rows import CurrentRowStore
from app.storage.sportsgameodds_reference import prepare_page, upsert_rows
from app.storage.store import stamp
from integration_tests.test_availability_worker import now, transport
from tests.test_availability_kalshi import fixture
from tests.test_availability_sportsbook import body, detection


def page(at, kickoff, alternates=1):
    data = json.loads(body(at,kickoff=kickoff,prices={k:("-120","+110") for k in ("fanduel","draftkings","prophetx")}))
    for odd in data['data'][0]['odds'].values():
        for book in odd['byBookmaker'].values():
            book.update(odds='-110',overUnder='7.5',lastUpdatedAt=at.isoformat())
            book['altLines'] = [dict(book['altLines'][0], overUnder=f'{8+i}.5', lastUpdatedAt=at.isoformat())
                                for i in range(alternates)]
    parsed = parse_page(json.dumps(data).encode(),at.isoformat())
    return replace(parsed, request_scope=dict(eventIDs='game',limit=1), received_at=at.isoformat())


def publish(db, *, minutes=25, alternate=True, at=None, price='.48', qty='50', expire=25, alternates=1):
    at = at or now()
    kickoff = at + timedelta(minutes=minutes)
    initial = page(at,kickoff,alternates)
    fee_mode.set_enabled(db, True)
    upsert_rows(db, prepare_page(initial))
    CurrentRowStore(db).upsert_records(current_rows(initial,initial.receipt_sha256)[0],now=at.isoformat())
    books = {}
    for alt in range(1 + (alternates if alternate else 0)):
        frozen = detection(at)
        book, rec = frozen['book'], frozen['record']
        rec['event']['scheduled_start'] = book['contract']['starts_at'] = kickoff.isoformat()
        if alt:
            book['contract']['signed_line'] = rec['selection']['signed_line'] = f'{15+2*alt}/2'
            book['market_id'] = book['route'] = rec['quote']['source']['native_market_id'] = (
                'KXNBATOTAL-TEST-ALT' if alt == 1 else f'KXNBATOTAL-TEST-ALT-{alt}')
        book.update(_record=rec, levels=[dict(price=price,quantity=qty)],source_at=at.isoformat(),
                    receipts=[dict(received_at=at.isoformat(),status=200,date=format_datetime(at,usegmt=True))],
                    valid_until=(at+timedelta(seconds=expire)).isoformat())
        books[book['market_id']] = book
    for start in range(0, len(books), 24):
        batch = dict(list(books.items())[start:start+24])
        assert native_trading.publish(db,batch,at=now())['published'] == len(batch)
    return kickoff


async def fresh(service, *, allowed, starts_at, **kwargs):
    assert not await allowed()
    sent = now()
    return dict(request_id='one',credits=1), replace(page(now(),stamp(starts_at)),request_started_at=sent.isoformat())


def response(request):
    ticker = request.url.params.get('tickers') or request.url.path.split('/')[-1]
    if request.url.path.endswith('/orderbooks'):
        data = dict(orderbooks=[dict(ticker=ticker,orderbook_fp=dict(no_dollars=[['0.5200','50.00']],
                                                                   yes_dollars=[['0.2800','91.00']]))])
    else:
        _, market = fixture()
        market.update(ticker=ticker,floor_strike=8.5 if ticker.endswith('ALT') else 7.5,
                      open_time=(now()-timedelta(hours=1)).isoformat(),close_time=(now()+timedelta(hours=1)).isoformat())
        data = dict(market=market)
    return httpx.Response(200,json=data,headers={'Date':format_datetime(now(),usegmt=True)})


async def verify(db, native):
    group = availability_checks.claim_event(db)
    from app.storage.main_measurements import report
    assert group, [g["reasons"] for g in report(db,availability.active_run(db))["games"]]
    with patch.object(worker.availability_sgo,'fetch',fresh):
        await worker.verify_event(db,native,object(),group)
    while job := availability_jobs.claim(db,'kalshi'):
        assert not verified_paper.claim(db,'kalshi')
        await worker.verify(db,native,job)


async def purchase(db):
    kickoff = publish(db)
    run = availability.active_run(db)
    game = db.execute('SELECT canonical_game_id FROM native_trading_offer WHERE venue=\'kalshi\' LIMIT 1').fetchone()
    main_sampler.sample_game(db,run,game['canonical_game_id'],kickoff)
    async with transport(response) as native:
        await verify(db,native)
        job = verified_paper.claim(db,'kalshi')
        assert job, db.execute("SELECT disposition,result->>'reason' reason FROM availability_observation").fetchall()
        await worker._verify_one(db,native,job)
    trade = db.execute('SELECT * FROM verified_paper_attempt WHERE run_id=%s',(run['id'],)).fetchone()
    assert trade['status'] == 'filled', trade['reason']
    return trade
