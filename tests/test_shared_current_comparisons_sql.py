"""Exact shared current/zero matrix on disposable PostgreSQL; no providers."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from functools import partial
import json
import os
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from app.collection.current_confirmation import Confirmations
from app.storage import ordinary_publication
from app.storage.coverage_latest import reconcile,read
from app.storage.current_rows import CurrentRowStore
from tests.test_broad_native_matrix_sql import NativeMatrixFixture
from tests.broad_pipeline_fixtures import captured_core_matrix


def confirmed(book,at,sequence=1):
    book=deepcopy(book);v=book['raw']['ref']['venue'];ref=book['raw']['ref']
    book['raw']['received_at']=(at+timedelta(milliseconds=5)).isoformat()
    if v=='kalshi':
        book['raw']['exchange_at']=None
        data=dict(type='orderbook_snapshot',sending_ts_ms=int(at.timestamp()*1000),sid=2,seq=sequence,msg=dict(market_ticker=ref['market_id']))
    else:
        book['raw']['exchange_at']=at.isoformat()
        data=dict(requestId='authored',subscriptionType='SUBSCRIPTION_TYPE_MARKET_DATA',marketData=dict(bids=[],offers=[],transactTime=at.isoformat()))
    tracker=Confirmations(v);tracker.begin(1)
    proof=tracker.observe(book,data,json.dumps(data).encode(),generation=1,request_id='authored',
        requested_at=(at-timedelta(seconds=1)).isoformat() if v=='kalshi' else None,
        sid=2 if v=='kalshi' else None,sequence=sequence if v=='kalshi' else None)
    book['book_confirmation']=proof
    return book


class SharedCurrentComparisonsSQL(NativeMatrixFixture):
    async def test_ordinary_owner_reads_last_good_and_commits_after_child_exit(self):
        from app.collection import coverage_worker
        from app.collection.runtime_status import HEARTBEAT_SECONDS
        from app.collection.background_work import BACKGROUND
        from app.storage import ordinary_owner
        from tests.latest_board_fixture import SOCKET

        rows,books=await captured_core_matrix(self.at)
        self.admit(rows,books)
        self.publish()
        with self.connect() as db:
            before=ordinary_publication.status(db)
        self.assertEqual(before['facts']['state'],'ready')
        real_launch=asyncio.create_subprocess_exec
        recovery_started=asyncio.Event()
        recover=asyncio.Event()
        launches=0
        code=f"""
from functools import partial
from app.collection.ordinary_worker import main
from app.storage import store
store.connect = partial(store.connect, {self.name!r})
raise SystemExit(main())
"""

        async def launch(*args,**kwargs):
            nonlocal launches
            launches+=1
            if launches==1:
                return await real_launch(sys.executable,'-c',
                    'import os,signal; os.kill(os.getpid(),signal.SIGUSR2)',**kwargs)
            recovery_started.set()
            await recover.wait()
            return await real_launch(sys.executable,'-c',code,*args[3:],
                env=dict(os.environ,PREDICT_DB_SOCKET=SOCKET,PREDICT_DB_ROLE='prediction_arb'),**kwargs)

        self.service.ingress=SimpleNamespace()
        owner=ordinary_owner.OrdinaryOwner(self.service)
        with TemporaryDirectory() as root, \
             patch.object(ordinary_owner,'ROOT',Path(root)), \
             patch.object(ordinary_owner,'TURN_INTERVAL_SECONDS',.05), \
             patch.object(coverage_worker.asyncio,'create_subprocess_exec',side_effect=launch), \
             patch.object(BACKGROUND,'acquisition_pressure',return_value=False), \
             patch.object(BACKGROUND,'critical_acquisition_pressure',return_value=False):
            await owner.start()
            try:
                await asyncio.wait_for(recovery_started.wait(),5)
                self.assertEqual(owner.progress['ordinary']['worker_failure']['exit_status'],-signal.SIGUSR2)
                with self.connect() as db:
                    self.assertEqual(ordinary_publication.status(db),before)
                last_good=await self.coherent()
                self.assertEqual(last_good['global_totals']['displayed_observations'],72)
                self.assertEqual(last_good['display_result_id'],before['result_id'])
                self.at+=timedelta(seconds=1)
                self.state.write(self.service)
                changed=deepcopy(rows[0])
                changed['quote']['times'].update(source_at=self.at.isoformat(),received_at=self.at.isoformat())
                with self.connect() as db:
                    CurrentRowStore(db).upsert_records([changed],now=self.at.isoformat())
                recover.set()
                async with asyncio.timeout(25):
                    while True:
                        with self.connect() as db:
                            after=ordinary_publication.status(db)
                        if after['generation']>before['generation'] and after['facts']['state']=='ready':
                            break
                        await asyncio.sleep(.05)
                self.assertEqual(after['facts']['component_count'],after['facts']['expected_components'])
                self.assertEqual(after['facts']['pending_components'],0)
                self.assertNotEqual(after['result_id'],before['result_id'])
                self.at=datetime.now(timezone.utc)
                # The collector stays alive while its calculation child restarts.
                # Synchronize the fixture heartbeat when returning to wall time.
                self.state.write(self.service)
                current=await self.coherent()
                self.assertEqual(current['display_result_id'],after['result_id'])
                self.assertEqual(current['publication_state'],'published',current['publication_reasons'])
                with self.connect() as db:
                    expired=read(db,at=(self.at+timedelta(seconds=HEARTBEAT_SECONDS+1)).isoformat())
                self.assertEqual(expired['publication_state'],'stale')
                self.assertIn('data_runtime_unhealthy',expired['publication_reasons'])
            finally:
                recover.set()
                await owner.close()

    async def test_complete_metadata_replaces_source_local_groups_without_losing_display(self):
        from app.storage import latest_board as archived

        def archive_group_count():
            with self.connect() as db:
                result=archived.reconcile(db,at=self.at.isoformat(),observations_only=True)
                self.assertTrue(result['published'],result)
                return db.execute('SELECT count(*) n FROM latest_board').fetchone()['n']

        rows,books=await captured_core_matrix(self.at);incomplete=deepcopy(rows)
        for row in incomplete:
            # A complete peer can now supply the occurrence context for an
            # exact-time join. Start with both sources missing that evidence.
            for field in ('season','stage'):
                row['event'][field]=None
                row['market_identity'][field]=None
            row['comparison_source_metadata']['comparison_admission']=dict(supported=False,reason='comparison_context_missing',missing_fields=['season','stage'])
        self.admit(incomplete,books);self.publish()
        with patch.object(archived,'utc',return_value=self.at.isoformat()):
            self.assertGreater(archive_group_count(),18)
        incomplete_counts=(await self.coherent())['global_totals']
        self.assertEqual(incomplete_counts['displayed_observations'],72)
        self.admit(rows,books)
        result=self.publish()
        self.assertTrue(result['published'],result)
        marker=archived.marker;calls=[0]
        def unrelated_noise(db,event_ids=None):
            calls[0]+=1;return marker(db,event_ids)+str(calls[0])
        with patch.object(archived,'utc',return_value=self.at.isoformat()), \
                patch.object(archived,'marker',unrelated_noise):
            self.assertEqual(archive_group_count(),18)
        value=await self.coherent()
        self.assertEqual(value['global_totals']['displayed_observations'],72)
        self.assertEqual(value['global_totals']['displayed_current_comparison_directions'],60)
        self.assertEqual(value['global_totals']['eligible_current_pairs'],30)

    async def test_changed_six_league_inputs_do_not_rehydrate_quiet_slate(self):
        rows,books=await captured_core_matrix(self.at);self.admit(rows,books)
        # Exhaust the wall-clock budget so each turn can finish only its reserved finance job.
        with patch.object(ordinary_publication, 'turn', partial(ordinary_publication.turn, turn_seconds=0)):
            self.publish()
        def components():
            with self.connect() as db:
                return {r['id']: r['result_id'] for r in db.execute("SELECT id,result_id FROM comparison_publication WHERE kind='component'")}
        before=components()
        self.at+=timedelta(seconds=1);self.state.write(self.service)
        changed=[]
        for sport in ('NFL','NCAAF','NBA','NCAAB','MLB','NHL'):
            row=deepcopy(next(r for r in rows if r['event']['competition']==sport and r['market_identity']['family']=='moneyline'))
            row['quote']['times'].update(source_at=self.at.isoformat(),received_at=self.at.isoformat());changed.append(row)
        with self.connect() as db:CurrentRowStore(db).upsert_records(changed,now=self.at.isoformat())
        with patch.object(CurrentRowStore,'hydrate_records',side_effect=AssertionError('ordinary prices rehydrated depth')):
            result=self.publish()
        self.assertTrue(result['published'],result)
        after=components()
        self.assertEqual(before.keys(),after.keys())
        self.assertEqual(sum(value == before[key] for key,value in after.items()),12)
        value=await self.coherent()
        self.assertEqual(value['global_totals']['displayed_current_comparison_directions'],60)

    async def test_source_continuity_loss_cannot_revive_an_old_confirmation(self):
        rows,books=await captured_core_matrix(self.at);self.admit(rows,books)
        self.publish()
        with self.connect() as db:
            store=CurrentRowStore(db)
            store.upsert_records([],source_status={'kalshi':dict(state='unavailable')},now=self.at.isoformat())
            store.upsert_records([],source_status={'kalshi':dict(state='available')},now=self.at.isoformat())
        self.publish()
        value=await self.coherent()
        self.assertEqual(value['global_totals']['eligible_current_pairs'],0)
        self.assertEqual(value['global_totals']['displayed_current_comparison_directions'],0)
        self.assertEqual(value['global_totals']['displayed_comparison_directions'],60)
        self.at+=timedelta(seconds=2);self.state.write(self.service)
        rows,books=await captured_core_matrix(self.at);self.admit(rows,books)
        self.publish()
        value=await self.coherent()
        self.assertEqual(value['global_totals']['eligible_current_pairs'],30)
    async def coherent(self):
        with self.connect() as db:
            reconcile(db,at=self.at.isoformat());return read(db,at=self.at.isoformat())

    async def test_complete_matrix_current_publication_pending_recovery_and_expiry(self):
        rows,books=await captured_core_matrix(self.at)
        self.admit(rows,books)
        pending=await self.coherent()
        counts=pending['global_totals']
        self.assertEqual(counts['retained_observations'],72)
        self.assertEqual(counts['eligible_current_pairs'],30)
        self.assertEqual(counts['input_current_peer_observations'],60)
        self.assertEqual(counts['publication_pending_directions'],60)
        self.assertEqual(counts['displayed_current_comparison_directions'],0)
        result=self.publish();self.assertTrue(result['published'],result)
        value=await self.coherent();counts=value['global_totals']
        self.assertEqual(counts['eligible_current_pairs'],30)
        self.assertEqual(counts['published_current_pairs'],30)
        self.assertEqual(counts['displayed_current_comparison_directions'],60)
        self.assertEqual(counts['publication_pending_directions'],0)
        self.assertEqual(counts['display_disagreement_directions'],0)
        # Ordinary status revisions cannot make an unchanged measured cohort stale.
        self.state.write(self.service)
        with self.connect() as db:
            still=read(db,at=self.at.isoformat())
            self.assertEqual(still['publication_state'],'published',still['publication_reasons'])
        self.at+=timedelta(seconds=31);self.state.write(self.service)
        expired=await self.coherent();counts=expired['global_totals']
        self.assertEqual(counts['eligible_current_pairs'],0)
        self.assertEqual(counts['supported_noncurrent_pairs'],30)
        self.assertEqual(counts['displayed_current_comparison_directions'],0)
        self.assertEqual(counts['displayed_comparison_directions'],60)
        self.assertEqual(counts['display_disagreement_directions'],0)
        self.assertEqual(counts['input_supported_observations'],60)
        self.service.runtime_id+='-replacement';self.state.write(self.service)
        with self.connect() as db:self.assertIn('runtime_changed_since_capture',read(db,at=self.at.isoformat())['publication_reasons'])

    async def test_confirmed_snapshot_after_delta_is_retained_without_price_clock_rewrite(self):
        rows,books=await captured_core_matrix(self.at)
        self.admit(rows,books)
        first=self.at;self.at+=timedelta(seconds=10)
        refreshed=[confirmed(b,self.at-timedelta(milliseconds=10)) for b in books]
        indexed={(b['raw']['ref']['venue'],b['raw']['ref']['market_id']):b for b in refreshed}
        updated=deepcopy(rows)
        for row in updated:
            q=row['quote'];b=indexed[(q['venue'],q['source']['native_market_id'])]
            q['book_confirmation']=deepcopy(b['book_confirmation'])
            if q['venue']=='kalshi':q['times'].update(source_at=None,source_time_kind='unknown')
            q['times']['received_at']=b['raw']['received_at']
        self.admit(updated,refreshed)
        with self.connect() as db:
            saved=CurrentRowStore(db).capture(include_depth=False)['records']
            self.assertEqual(sum(r['quote'].get('book_confirmation') is not None for r in saved),72)
            self.assertEqual(sum(r['quote']['times']['source_at'] is None for r in saved),36)
            self.assertEqual(db.execute('SELECT count(*) n FROM current_native_book WHERE confirmation IS NOT NULL').fetchone()['n'],36)
        # The old priced book clock would now be expired. Its exact confirmed
        # replacement remains current through its own independent expiry.
        self.at=first+timedelta(seconds=35);self.state.write(self.service)
        result=self.publish();self.assertTrue(result['published'],result)
        value=await self.coherent();self.assertEqual(value['global_totals']['displayed_current_comparison_directions'],60)
        # A late old delta cannot replace that confirmed snapshot.
        self.admit(rows,books)
        with self.connect() as db:
            saved=CurrentRowStore(db).capture(include_depth=False)['records']
            self.assertEqual(sum(r['quote'].get('book_confirmation') is not None for r in saved),72)
        self.at=first+timedelta(seconds=41);self.state.write(self.service)
        value=await self.coherent();self.assertEqual(value['global_totals']['eligible_current_pairs'],0)
        self.assertEqual(value['global_totals']['supported_noncurrent_pairs'],30)
