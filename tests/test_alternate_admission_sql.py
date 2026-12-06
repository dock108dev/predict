"""Alternate/featured replacements remain independently authoritative in SQL."""
from unittest import skipUnless
from app.collection.current_aggregate_admission import admit,admit_alternate
from app.storage.current_rows import CurrentRowStore
from tests.latest_board_fixture import LatestBoardFixture,SOCKET
from tests.test_sc09_product import alternate_fixture,AT
from tests.test_current_aggregate import body


@skipUnless(SOCKET,'Disposable PostgreSQL required')
class AlternateAdmissionSQL(LatestBoardFixture):
    async def test_exact_missing_event_withdraws_only_its_alternate_scope(self):
        import json
        from unittest.mock import patch
        from offline.odds_api.alternate_acquisition import _save_response
        payload=json.loads(alternate_fixture());eid=payload['id']
        alt,_,_=admit_alternate(json.dumps(payload).encode(),'MLB',AT)
        payload['id']='different-source-event'
        peer,_,_=admit_alternate(json.dumps(payload).encode(),'MLB',AT)
        featured=admit(body(books=('novig','pinnacle')),'MLB',AT)
        with self.connect() as db:
            store=CurrentRowStore(db);store.upsert_records([*alt,*peer,*featured],now=AT)
            original_featured=db.execute("SELECT c.id,c.revision,o.revision offer_revision FROM current_contract c JOIN current_offer o ON o.contract_id=c.id WHERE c.venue='novig' AND c.native_market_id NOT LIKE 'alternate:%%' ORDER BY c.id").fetchall()
        with patch('app.storage.store.connect',side_effect=self.connect),patch('app.storage.current_rows.utc',return_value=AT):
            _save_response('MLB',eid,dict(event_missing=True,received_at=AT),'test-cycle')
        with self.connect() as db:
            rows=db.execute("SELECT e.native_event_id,c.native_market_id FROM current_contract c JOIN current_event e ON e.id=c.event_id WHERE c.venue='novig'").fetchall()
            retained_featured=db.execute("SELECT c.id,c.revision,o.revision offer_revision FROM current_contract c JOIN current_offer o ON o.contract_id=c.id WHERE c.venue='novig' AND c.native_market_id NOT LIKE 'alternate:%%' ORDER BY c.id").fetchall()
        self.assertFalse(any(r['native_event_id']==eid and r['native_market_id'].startswith('alternate:') for r in rows))
        self.assertEqual(sum(r['native_event_id']=='different-source-event' for r in rows),8)
        self.assertTrue(original_featured)
        self.assertEqual(retained_featured,original_featured)

    async def test_route_replacement_does_not_erase_other_route(self):
        alt,_,errors=admit_alternate(alternate_fixture(),'MLB',AT)
        self.assertFalse(errors)
        featured=admit(body(books=('novig','pinnacle')),'MLB',AT)
        scope=dict(venue='novig',competition='MLB',received_at=AT)
        with self.connect() as db:
            store=CurrentRowStore(db)
            store.upsert_records(alt,now=AT)
            store.upsert_records(featured,now=AT,authoritative=True,scopes=[dict(scope,aggregate_route='featured')])
            count=lambda:db.execute("SELECT count(*) n FROM current_contract WHERE venue='novig' AND native_market_id LIKE 'alternate:%%'").fetchone()['n']
            self.assertEqual(count(),8)
            store.upsert_records([],now=AT,authoritative=True,scopes=[dict(scope,aggregate_route='alternate')])
            self.assertEqual(count(),0)
            self.assertEqual(db.execute("SELECT count(*) n FROM current_contract c JOIN current_event e ON e.id=c.event_id WHERE c.venue='novig' AND e.competition='MLB' AND c.native_market_id NOT LIKE 'alternate:%%'").fetchone()['n'],6)

    async def test_paid_alternate_receipt_retries_local_lock_and_preserves_stop(self):
        import asyncio
        from unittest.mock import patch
        from app.storage.current_rows import LOCK
        from offline.odds_api.alternate_acquisition import save_response, _save_response, priority_requests
        from offline.odds_api.current_quota import QuotaStop
        import json
        payload=alternate_fixture();eid=json.loads(payload)['id']
        response=dict(body=payload,received_at=AT)
        def connection():
            db=self.connect();db.execute("SET lock_timeout='30ms'");return db
        with self.connect() as blocker, patch('app.storage.store.connect',side_effect=connection), \
                patch('app.storage.current_rows.utc',return_value=AT), \
                patch('offline.odds_api.alternate_acquisition._save_response',wraps=_save_response) as attempts:
            blocker.execute('SELECT pg_advisory_lock(%s)',(LOCK,))
            task=asyncio.create_task(asyncio.to_thread(save_response,'MLB',eid,response,'authored-cycle'))
            for _ in range(100):
                if attempts.call_count>1:break
                await asyncio.sleep(.02)
            self.assertGreater(attempts.call_count,1)
            blocker.execute('SELECT pg_advisory_unlock(%s)',(LOCK,))
            await asyncio.wait_for(task,5)
            with self.connect() as db:
                raw=db.execute("""SELECT received_at,disposition FROM current_aggregate_receipt
                    WHERE provider='the_odds_api' AND kind='alternate' AND event_id=%s""",(eid,)).fetchone()
                from app.storage.store import stamp
                self.assertEqual(raw['received_at'],stamp(AT))
                self.assertEqual(raw['disposition'],'admitted_exact_lines')
            ordered=priority_requests([dict(sport='MLB',event_id=eid),dict(sport='MLB',event_id='unseen')],['MLB'])
            self.assertEqual([r['event_id'] for r in ordered],['unseen',eid])
            with self.connect() as db:
                db.execute('UPDATE data_runtime SET global_stopped=true')
            with self.assertRaisesRegex(QuotaStop,'owner_stopped'):
                await asyncio.to_thread(save_response,'MLB',eid,response,'authored-cycle')

    async def test_alternate_admission_rollback_preserves_prior_receipt_and_quotes(self):
        from datetime import timedelta
        import json
        from unittest.mock import patch
        from offline.odds_api.alternate_acquisition import _save_response
        from app.collection.runtime_status import AUTHORITY_LOCK
        from app.storage.store import stamp

        payload = alternate_fixture()
        event_id = json.loads(payload)['id']
        with (patch('app.storage.store.connect', side_effect=self.connect),
              patch('app.storage.current_rows.utc', return_value=AT)):
            _save_response('MLB', event_id, dict(body=payload, received_at=AT), 'previous-cycle')

            def saved(db):
                receipt = db.execute("""SELECT received_at,cycle_id,receipt_sha256,disposition,payload
                    FROM current_aggregate_receipt WHERE provider='the_odds_api' AND kind='alternate'
                    AND sport='MLB' AND event_id=%s""", (event_id,)).fetchone()
                offers = db.execute("""SELECT o.* FROM current_offer o JOIN current_contract c ON c.id=o.contract_id
                    JOIN current_event e ON e.id=c.event_id WHERE e.native_event_id=%s
                    AND c.native_market_id LIKE 'alternate:%%' ORDER BY o.contract_id""", (event_id,)).fetchall()
                return receipt, offers

            with self.connect() as db:
                before = saved(db)
            self.assertTrue(before[1])
            later = (stamp(AT) + timedelta(seconds=1)).isoformat()
            upsert = CurrentRowStore.upsert_records

            def fail_after_quotes(store, *args, **kwargs):
                upsert(store, *args, **kwargs)
                with self.connect() as control:
                    lock = control.execute('SELECT pg_try_advisory_xact_lock(%s) AS held',
                                           (AUTHORITY_LOCK,)).fetchone()
                    self.assertFalse(lock['held'])
                raise RuntimeError('admission failed')

            with patch.object(CurrentRowStore, 'upsert_records', fail_after_quotes):
                with self.assertRaisesRegex(RuntimeError, 'admission failed'):
                    _save_response('MLB', event_id, dict(body=payload, received_at=later), 'interrupted-cycle')
            with self.connect() as db:
                self.assertEqual(saved(db), before)

    async def test_alternate_waits_for_current_rows_before_taking_control_lock(self):
        import asyncio
        import json
        from unittest.mock import patch
        from offline.odds_api.alternate_acquisition import _save_response
        from app.collection.runtime_status import AUTHORITY_LOCK
        from app.storage.current_rows import LOCK

        payload = alternate_fixture()
        event_id = json.loads(payload)['id']

        def connection():
            db = self.connect()
            db.execute("SET application_name='alternate_lock_order_fixture'")
            db.execute("SET lock_timeout='5s'")
            return db

        with (self.connect() as publisher, self.connect() as observer,
              patch('app.storage.store.connect', side_effect=connection),
              patch('app.storage.current_rows.utc', return_value=AT)):
            with publisher.transaction():
                publisher.execute('SELECT pg_advisory_xact_lock(%s)', (LOCK,))
                task = asyncio.create_task(asyncio.to_thread(
                    _save_response, 'MLB', event_id, dict(body=payload, received_at=AT), 'test-cycle'))
                for _ in range(100):
                    waiting = observer.execute("""SELECT 1 FROM pg_stat_activity
                        WHERE application_name='alternate_lock_order_fixture'
                        AND %s=ANY(pg_blocking_pids(pid))""", (publisher.info.backend_pid,)).fetchone()
                    if waiting:
                        break
                    await asyncio.sleep(.02)
                self.assertIsNotNone(waiting)
                control = observer.execute('SELECT pg_try_advisory_xact_lock(%s) AS held',
                                           (AUTHORITY_LOCK,)).fetchone()
                self.assertTrue(control['held'])
            await asyncio.wait_for(task, 5)
