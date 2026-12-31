"""The real T−10 writer and a signed Paper transport with separate venue IDs."""

from tests import legacy_campaign_fixture
from datetime import timedelta
from decimal import Decimal
from email.utils import format_datetime
from fractions import Fraction as F
import json
import os
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from app.collection.novig_experiment_depth import MARKETS_PATH, _fee
from app.comparison.experiment_depth_execution import NOVIG_PRICE_BANDS
from app.comparison.sgo_native_binding import settlement_profile
from app.research import execution_framework as execution, experiment, novig_paper_automation as auto
from app.research import paper_campaigns
from app.research.novig_paper_execution import NovigPaper, PAPER_KEY_FILE, PAPER_KEY_ID, PAPER_HOST
from app.storage.store import hashed, stamp
from tests.test_execution_framework import PHASE_TERMS
from tests.test_native_trading_sql import native_book
from tests.test_paper_first_decision_wave_sql import seed_dashboard_wave


class PaperVenue:
    def __init__(self, root):
        self.private = Ed25519PrivateKey.generate()
        key = Path(root) / 'test-paper.pem'
        key.write_bytes(self.private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        self.env = {PAPER_KEY_FILE:str(key), PAPER_KEY_ID:str(uuid4())}
        self.event, self.market, self.home, self.away, self.order, self.fill, self.bid = (str(uuid4()) for _ in range(7))
        self.subjects = {side:str(uuid4()) for side in ('home','away')}
        self.source_subjects = {side:str(uuid4()) for side in self.subjects}
        self.labels = {}
        self.participant_names = {}
        self.league = 'NBA'
        self.strike = '-1.5'
        self.buy_side = 'home'
        self.start = None
        self.sr = 'sr:match:123456'
        self.posts = []
        self.mode = 'fill'
        self.ask = Decimal('.285')
        self.after_book = None
        self.order_record = None
        self.readable = True

    def adapter(self):
        with patch.dict(os.environ, self.env):
            return NovigPaper(transport=httpx.MockTransport(self._respond))

    def _respond(self, request):
        from base64 import b64decode
        from hashlib import sha256

        assert str(request.url).startswith(PAPER_HOST + '/')
        text = '\n'.join(('NOVIG-V3', request.headers['Novig-Timestamp'], request.method,
                           request.url.path, request.url.query.decode(), sha256(request.content).hexdigest()))
        self.private.public_key().verify(b64decode(request.headers['Novig-Signature']), text.encode())
        path = request.url.path
        now = experiment.utc()
        date = format_datetime(now - timedelta(seconds=15) if self.mode == 'stale' and path.endswith('/book')
                               else now, usegmt=True)
        event = dict(eventId=self.event, league=self.league, startsTs=int(self.start.timestamp()*1000),
                     ids={'sr':self.sr}, status='OPEN_PREGAME')
        market = dict(eventId=self.event, marketId=self.market, marketType='SPREAD', status='OPEN',
                      period='first_half' if self.mode == 'wrong_period' else 'full_game',
                      startsTs=event['startsTs'], strike='-2.5' if self.mode == 'wrong_line' else self.strike,
                      voids='FMV', fee=PHASE_TERMS)
        home_line = f"{Decimal(market['strike']):+}"
        away_line = f"{-Decimal(market['strike']):+}"
        market['outcomes'] = [dict(outcomeId=self.home, subjectId=self.subjects['home'], name=self.labels['home']+' '+home_line,
                                   side='AWAY' if self.mode == 'wrong_side' else 'HOME', status='TBD'),
                              dict(outcomeId=self.away, subjectId=self.subjects['away'], name=self.labels['away']+' '+away_line,
                                   side='HOME' if self.mode == 'wrong_side' else 'AWAY', status='TBD')]
        if path == '/v3/catalog/events':
            value = {'items':[] if self.mode=='unavailable' else [event]}
            if self.mode == 'ambiguous':
                value['items'].append(dict(event, eventId=str(uuid4())))
        elif path == '/v3/catalog/events/'+self.event:
            value = event
        elif path == '/v3/catalog/participants':
            assert request.url.params.get('event') == self.event
            roles = list(self.subjects)
            if self.mode == 'reversed_participants':
                roles.reverse()
            home, away = (self.subjects[side] for side in roles)
            value = {'items': [dict(eventId=self.event, homeCompetitorId=home, awayCompetitorId=away,
                competitors=[dict(competitorId=subject, name=self.participant_names[side],
                                  shortName=self.labels[side], symbol=self.labels[side])
                             for side, subject in self.subjects.items()])]}
        elif path == '/v3/catalog/markets':
            value = {'items':[market]}
        elif path == '/v3/catalog/markets/'+self.market:
            value = market
        elif path == '/v3/catalog/markets/'+self.market+'/book':
            if self.after_book:
                self.after_book()
            # Price is the opposite resting bid. The new buy crosses at 0.285.
            opposite = self.away if self.buy_side == 'home' else self.home
            value = dict(marketId=self.market,seq=11,orders={opposite:[
                dict(orderId=self.bid,price=str(1-self.ask),qty=50 if self.mode=='thin' else 5000)]})
        elif path == '/v3/orders' and request.method == 'POST':
            body = json.loads(request.content)
            self.posts.append(body)
            assert set(body) == {'clientId','outcomeId','price','qty','tif'}
            assert body['outcomeId'] == self.home and body['tif'] == 'FOK'
            assert body['qty'] > 1 and F(body['price']) == F('.285')
            self.order_record = dict(body, orderId=self.order, marketId=self.market,
                                     status='REJECTED' if self.mode=='race' else 'FILLED',
                                     remaining=0)
            if self.mode == 'race':
                self.order_record['rejectReason'] = 'FOK_INSUFFICIENT_DEPTH'
            if self.mode == 'lost':
                raise httpx.ReadTimeout('acceptance lost', request=request)
            return httpx.Response(201,json=dict(clientId=body['clientId'],orderId=self.order))
        elif path == '/v3/orders/'+self.order:
            value = self.order_record
        elif path == '/v3/orders':
            value = {'items':[self.order_record] if self.readable and
                     request.url.params.get('status') == self.order_record['status'] else []}
        elif path == '/v3/portfolio/fills':
            value = {'items':[]}
            if self.mode != 'race':
                r = self.order_record
                qty = r['qty']-1 if self.mode == 'partial' else r['qty']
                fill = {k:r[k] for k in ('orderId','clientId','outcomeId','marketId')}
                fill.update(fillId=self.fill,qty=qty,cost=str(Decimal(r['price'])*qty/100),
                            fee=str(execution.modeled_fee(PHASE_TERMS,'OPEN_PREGAME',Decimal(r['price']),qty)),
                            taker=True,ts=int((self.start-timedelta(minutes=7)).timestamp()*1000))
                value['items'] = [fill, fill]  # The signed replay must be idempotent.
        else:
            raise AssertionError(path)
        return httpx.Response(200,json=value,headers={'Date':date})


def setup_campaign(db, at):
    # Keep immutable times from the fixture week; alias only the selected ID.
    def cid(value):
        if isinstance(value, dict) and value.get('variant') == 'win_25':
            return auto.CAMPAIGN
        return hashed(value)

    with patch.object(paper_campaigns, 'hashed', side_effect=cid):
        week = legacy_campaign_fixture.activate_novig_week(db)
    execution.save_preview(db, auto.CAMPAIGN)
    running_sources(db, at)
    return [row['id'] for row in week['variants'] if row['id'] != week['id']]


def running_sources(db, at):
    db.execute("""INSERT INTO data_runtime(singleton,runtime_id,owner_pid,started_at,heartbeat_at,state,config,
                  source_status,dispatch,status,fingerprint) VALUES (true,'fixture',1,%s,%s,'running',
                  '{}'::jsonb,'{}'::jsonb,true,'{}'::jsonb,'fixture')
                  ON CONFLICT (singleton) DO UPDATE SET heartbeat_at=EXCLUDED.heartbeat_at,
                      state='running',dispatch=true,global_stopped=false,paused_sources='[]'""", (at, at))


def production_receipt(book):
    book['price_bands'] = [list(band) for band in NOVIG_PRICE_BANDS]
    book['receipts'] = [dict(source='novig_public_v3', status=200,
                             path=f"{MARKETS_PATH}/{book['market_id']}/book", sequence=book['sequence'],
                             date=format_datetime(stamp(book['received_at']), usegmt=True),
                             requested_at=book['received_at'], received_at=book['received_at'], sha256='1'*64)]
    return book


def seed(fixture, db, venue, *, label='fixture-win-25', price='.30', quote_age=timedelta(),
         production_fee=False, target=None):
    now = experiment.utc()
    target = target or now - timedelta(seconds=1)
    venue.start = stamp(experiment.clock(target+timedelta(minutes=10)))
    # Novig catalog clocks use milliseconds.
    venue.start = venue.start.replace(microsecond=venue.start.microsecond//1000*1000)
    target = venue.start - timedelta(minutes=10)

    def source_book(*args, **kwargs):
        source, book = native_book(*args, **kwargs)
        record = book['_record']
        record['event']['shared_provider_ids'] = {'sportradar_match_urn':venue.sr}
        event = record['event']
        event['native_role_evidence']['subjects'] = venue.source_subjects
        names = {identity:name for name,identity in event['participants'].items()}
        venue.labels = {side:names[event[side]] for side in venue.subjects}
        record['market_identity']['rules'] = hashed(settlement_profile('NBA','spread',F('-1.5'),'FMV'))
        if production_fee:
            book['fee'] = _fee(PHASE_TERMS, stamp(book['received_at']), dashboard=True)
        return source, book

    with patch('tests.test_paper_first_decision_wave_sql.native_book', side_effect=source_book):
        return seed_dashboard_wave(fixture, db, now-quote_age, target, variant=(label,'BOS','LAL'),
                                   quotes=[('production-market-'+label,price,'6000')],
                                   main_spread='production-market-'+label, selected_bid='.26', production=True)


def fingerprint(db):
    return {table:db.execute('SELECT to_jsonb(d) value FROM '+table+' d ORDER BY to_jsonb(d)::text').fetchall()
            for table in ('paper_first_decision','paper_first_decision_grade','paper_price_audit_decision')}
