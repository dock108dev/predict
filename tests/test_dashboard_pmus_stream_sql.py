"""One eligible official Polymarket US image reaches the normal Dashboard SQL owner."""

from datetime import timedelta
from email.utils import format_datetime
from types import SimpleNamespace
from unittest import skipUnless

from app.collection.native_trading import NativeTrading
from app.collection.native_trading_identity import expected, native_event, record
from app.comparison.native_observation import STREAM_GAP
from app.dashboard.receipt_audit import ReceiptScope, report
from app.storage import native_trading
from app.storage.store import stamp
from tests.latest_board_fixture import LatestBoardFixture, SOCKET
from tests.test_dashboard_pmus_stream import AT, market_stream


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class DashboardMarketStreamSQL(LatestBoardFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        with self.connect() as db:
            db.execute('TRUNCATE native_trading_offer, native_trading_snapshot CASCADE')

    def paired_market(self):
        kickoff = AT + timedelta(hours=14)
        event = native_event(
            "polymarket_us",
            "live-pmus-fixture",
            "NBA",
            kickoff,
            {"home": "NBA:CLE", "away": "NBA:MIA"},
            {"home": "Cleveland Cavaliers", "away": "Miami Heat"},
            proof={"fixture": "official market shape and exact sides"},
        )
        slug = "aec-nba-mia-cle-2026-11-29"
        settlement = dict(
            available=True,
            rule_id="verified-full-game",
            overtime="included",
            equality="not_feasible",
        )
        service = SimpleNamespace(
            dispatch=True, globally_stopped=False, paused_sources=set()
        )
        now = [AT]
        with self.connect() as db:
            snapshot = db.execute('SELECT runtime_id FROM public.data_runtime WHERE singleton').fetchone()
            db.execute('UPDATE public.data_runtime SET started_at=%s,heartbeat_at=%s WHERE singleton', (AT, AT))
            service.runtime_id = str(snapshot['runtime_id'])
        trader = NativeTrading(
            SimpleNamespace(service=service, _near_checkpoint=lambda: False),
            connector=self.connect,
            now=lambda: now[0],
        )
        for side, direction, opposite in (
            ("away", "Long", "Short"),
            ("home", "Short", "Long"),
        ):
            selection = record(
                "polymarket_us",
                event,
                "moneyline",
                direction,
                direction,
                "moneyline",
                side,
                None,
                settlement=settlement,
                main=True,
            )
            contract = expected(selection)
            cid = contract["contract_id"]
            trader.bindings[cid] = dict(
                _record=selection,
                venue="polymarket_us",
                market_id="moneyline",
                route=slug,
                event_id=event["id"],
                native_side=direction,
                outcome_id=direction,
                opposite_outcome_id=opposite,
                scheduled_start=kickoff.isoformat(),
                reason=None,
                liquidity=None,
                payout_usd="1",
                currency="USD",
                quantity_increment=".01",
                quantity_minimum=".01",
                price_bands=[[".01", ".99", ".01"]],
                fee=dict(model="polymarket_us_standard_taker_bound", coefficient=".11"),
                contract=dict(contract, phase="pregame", settlement=settlement),
                identity_receipts=[],
                terms_valid_until=(AT + timedelta(seconds=23)).isoformat(),
            )
        return trader, slug, now, kickoff

    async def test_far_main_stream_remains_on_dashboard_through_quiet_time_gap_and_resync(self):
        trader, slug, now, kickoff = self.paired_market()
        self.assertEqual(trader.references, {})
        trader.stream, socket = await market_stream(lambda: now[0])
        trader.stream.receipt_observer = trader.note_receipt

        async def no_fallback(needed, cutoff, *, batch, pace_polymarket, dashboard):
            self.assertFalse(needed)
            return {}

        try:
            plan, subscriptions = trader._book_plan("polymarket_us")
            observations = await trader.read_exchanges(
                SimpleNamespace(read_native=no_fallback),
                trader.stream,
                plan,
                subscriptions,
                AT + timedelta(seconds=6),
            )
            self.assertEqual(set(observations), set(trader.bindings))
            self.assertEqual(socket.command["marketSlugs"], [slug])
            self.assertEqual(trader.write(observations)["published"], 2)
            await trader.flush_receipts("polymarket_us")
        finally:
            now[0] += timedelta(seconds=61)
            await trader.stream.close()

        proof = next(iter(observations.values()))["receipts"][0]
        scoped = ReceiptScope(AT-timedelta(seconds=1), now[0], receipt=proof["receipt_id"])
        identified = report(scoped, connector=self.connect)["sections"]
        (receipt,) = identified["receipt"]["rows"]
        (item,) = identified["items"]["rows"]
        self.assertEqual(receipt["lane"], "stream")
        self.assertEqual((receipt["item_count"], receipt["accounted_count"], receipt["unaccounted_count"]), (1, 1, 0))
        self.assertEqual(receipt["scope"]["subscription"], proof["subscription_id"])
        self.assertEqual(receipt["scope"]["connection"], proof["connection_id"])
        self.assertEqual((item["locator"], item["disposition"]), (slug, "accepted"))
        destinations = {entry["offer_id"]: entry["revision"] for entry in item["destinations"]
                        if entry.get("kind") == "offer"}
        self.assertEqual(set(destinations), set(observations))
        for revision in destinations.values():
            reverse = report(ReceiptScope(scoped.start, scoped.end, revision=revision), connector=self.connect)
            (source,) = reverse["sections"]["reverse"]["rows"]
            self.assertEqual(source["receipt_id"], proof["receipt_id"])

        with self.connect() as db, db.transaction():
            db.execute("SET TRANSACTION READ ONLY")
            board = native_trading.dashboard(
                db, at=AT, until=AT + timedelta(days=1), view="all"
            )
            self.assertEqual(len(board["rows"]), 2)
            self.assertFalse(
                native_trading.dashboard(db, at=AT, until=AT + timedelta(days=1))[
                    "rows"
                ]
            )
            prices = {
                row["side"]: row["posted"]["native_price_probability"]
                for row in board["rows"]
            }
            self.assertEqual(prices, {"away": "0.51", "home": "0.5"})
            row = next(row for row in board["rows"] if row["side"] == "away")
            query = dict(
                offer_id=row["id"],
                **{key: row[key] for key in ("market_id", "pull_id", "revision")},
            )
            preview = native_trading.detail(
                db, dict(query, amount="10"), at=AT, stake="10"
            )
            self.assertEqual(preview["liquidity"]["size_status"], "full_size")
            self.assertIsNone(preview["liquidity"]["modeled_net_ev"])
            self.assertEqual(
                preview["liquidity_evidence"]["receipts"][0]["source"],
                "polymarket_us_market_stream",
            )
            pregame = native_trading.fresh_books(
                db, at=AT, until=AT + timedelta(days=1)
            )
            (expiry,) = next(
                value["expiries"]
                for value in pregame
                if value["venue"] == "polymarket_us"
            )
            self.assertEqual(expiry["count"], 1)
            self.assertEqual(stamp(expiry["at"]), kickoff)
            later = AT + timedelta(seconds=60)
            # A quiet book still has a healthy independent collector heartbeat.
            with self.connect() as runtime:
                runtime.execute('UPDATE public.data_runtime SET heartbeat_at=%s WHERE singleton', (later,))
            scoped = native_trading.dashboard(
                db, at=later, until=later + timedelta(days=1), view="all"
            )
            self.assertEqual({row["book_status"] for row in scoped["rows"]}, {"fresh"})
            self.assertEqual({row["side"]: row["posted"]["native_price_probability"]
                              for row in scoped["rows"]}, prices)

        gaps = trader._stream_gap_rows(trader.stream.gaps, startup=False, runtime_id=None)
        self.assertEqual(set(gaps), set(observations))
        self.assertEqual(trader.write(gaps)["published"], 2)
        self.assertEqual(trader.write(observations)["state"], "deferred")
        with self.connect() as db:
            current = native_trading.dashboard(db, at=now[0], until=now[0] + timedelta(days=1), view="all")
            self.assertEqual(len(current["rows"]), 2)
            self.assertEqual({row["book_status"] for row in current["rows"]}, {"needs_recheck"})
            self.assertEqual({row["side"]: row["posted"]["native_price_probability"]
                              for row in current["rows"]}, prices)
            self.assertEqual({row["reason"] for row in (saved["book"] for saved in db.execute(
                "SELECT book FROM public.native_trading_offer WHERE venue='polymarket_us'"))}, {STREAM_GAP})

        now[0] += timedelta(seconds=1)
        original = observations[row["id"]]
        cached = dict(original, received_at=now[0].isoformat(),
                      receipts=[dict(status=200, received_at=now[0].isoformat(),
                                     headers=dict(date=format_datetime(AT, usegmt=True)))])
        self.assertEqual(trader.write({row['id']: cached})['published'], 0)
        rest = dict(original, source_at=now[0].isoformat(), received_at=now[0].isoformat(),
                    receipts=[dict(status=200, received_at=now[0].isoformat(),
                                   headers=dict(date=format_datetime(now[0], usegmt=True)))])
        self.assertEqual(trader.write({row["id"]: rest})["published"], 1)
        self.assertEqual(trader.write(gaps)["published"], 0)
        with self.connect() as db:
            result = db.execute("SELECT book FROM public.native_trading_offer WHERE id=%s", (row["id"],)).fetchone()
            self.assertEqual(result["book"]["source_at"], rest["source_at"])
            self.assertIsNone(result["book"]["reason"])


        from app.storage.receipt_audit import prune

        with self.connect() as db:
            prune(db, AT+timedelta(minutes=16))
            self.assertIsNone(db.execute("SELECT 1 FROM receipt_audit_item WHERE receipt_id=%s",
                                         (proof["receipt_id"],)).fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM receipt_audit_use WHERE revision=ANY(%s)",
                                         (list(destinations.values()),)).fetchone())
        expired = report(ReceiptScope(AT-timedelta(seconds=1), now[0], receipt=proof["receipt_id"]),
                         connector=self.connect)
        self.assertIn("receipt_outside_retention_or_missing", expired["evidence_gaps"])
        for revision in destinations.values():
            reverse = report(ReceiptScope(AT-timedelta(seconds=1), now[0], revision=revision),
                             connector=self.connect)
            self.assertEqual(reverse["sections"]["reverse"]["rows"][0]["receipt_id"], proof["receipt_id"])

        # A default-page reprice can ask for a new book. Keep the old
        # version until the regular paired reader receives the response.
        import httpx
        from app.collection.native_experiment_depth import NativeExperimentDepth
        from app.dashboard.visible_offers import RankedBooks
        from app.storage.native_trading_views import VIEW_CHANNEL

        now[0] = AT + timedelta(minutes=61)
        old = dict(row, calculation=dict(net_ev_ratio='0.1'), published_at=now[0].isoformat())
        with self.connect() as listener:
            listener.execute(f'LISTEN {VIEW_CHANNEL}')
            RankedBooks(self.connect)._notify(dict(rows=[old], snapshot_built_at=now[0].isoformat()))
            notice, = listener.notifies(timeout=1, stop_after=1)
            trader.note_visible(notice.payload)
        self.assertEqual(trader.pmus_overdue, [row['id']])
        calls = []
        def serve(request):
            calls.append(request.url.path)
            data = dict(marketSlug=slug, state='MARKET_STATE_OPEN', transactTime=now[0].isoformat(),
                        bids=[dict(px=dict(value='0.49', currency='USD'), qty='200')],
                        offers=[dict(px=dict(value='0.52', currency='USD'), qty='200')])
            return httpx.Response(200, headers={'Date': format_datetime(now[0])}, json={'marketData': data})

        from app.collection.native_receipt_audit import observation_receipts
        linked = set()
        client = httpx.AsyncClient(transport=httpx.MockTransport(serve))
        async with NativeExperimentDepth(client=client, now=lambda: now[0]) as venue:
            for _ in range(2):
                for b in trader.bindings.values():
                    b['terms_valid_until'] = (now[0]+timedelta(seconds=30)).isoformat()
                plan, _ = trader._book_plan('polymarket_us')
                fresh = await trader.read_exchanges(venue, None, plan, {}, now[0]+timedelta(seconds=6))
                self.assertEqual(len(fresh), 2)
                for physical in observation_receipts(fresh):
                    trader.note_receipt(physical)
                self.assertEqual(trader.write(fresh)['published'], 2)
                await trader.flush_receipts('polymarket_us')
                with self.connect() as db:
                    db.execute('UPDATE public.data_runtime SET heartbeat_at=%s WHERE singleton', (now[0],))
                    changed = native_trading.dashboard(db, at=now[0], until=now[0]+timedelta(days=1), view='all')
                    self.assertEqual({r['side']: r['posted']['native_price_probability'] for r in changed['rows']},
                                     {'away': '0.52', 'home': '0.51'})
                    self.assertEqual({stamp(r['times']['received_at']) for r in changed['rows']}, {now[0]})
                    pairs = db.execute('''SELECT u.revision, n.receipt_id
                        FROM receipt_audit_use u JOIN receipt_audit_native n ON n.receipt_id=ANY(u.receipts)
                        WHERE u.revision=ANY(%s)''', ([r['revision'] for r in changed['rows']],)).fetchall()
                    self.assertEqual(len(pairs), 2)
                    receipt = fresh[row['id']]['receipts'][0]['receipt_id']
                    self.assertEqual({pair['receipt_id'] for pair in pairs}, {receipt})
                    linked.add(receipt)
                now[0] += timedelta(seconds=31)
        self.assertEqual(len(linked), 2)
        self.assertEqual(len(calls), 2)

    async def test_http_poll_during_discovery_preserves_both_sides_and_terminal_decisions(self):
        import asyncio
        import httpx
        from app.collection.native_experiment_depth import NativeExperimentDepth

        trader, slug, now, _ = self.paired_market()
        def serve(request):
            data = dict(marketSlug=slug, state='MARKET_STATE_OPEN', transactTime=now[0].isoformat(),
                        bids=[dict(px=dict(value='0.49', currency='USD'), qty='200')],
                        offers=[dict(px=dict(value='0.52', currency='USD'), qty='150')])
            return httpx.Response(200, headers={'Date': format_datetime(now[0])}, json={'marketData': data})

        async with NativeExperimentDepth(client=httpx.AsyncClient(transport=httpx.MockTransport(serve)),
                                         now=lambda: now[0]) as venue:
            async with trader._publication_slot(due=False):
                discovery = asyncio.create_task(trader.save(trader.bindings))
                await asyncio.sleep(0)
                self.assertEqual(set(trader.pending_publications), set(trader.bindings))
                fresh = await trader.read_exchanges(venue, None, trader.bindings, {}, now[0]+timedelta(seconds=6))
                polled = asyncio.create_task(trader.save(fresh))
                await asyncio.sleep(0)
            self.assertTrue(all(await asyncio.gather(discovery, polled)))

        def heads():
            with self.connect() as db:
                return {r['id']: (r['snapshot_id'], r['book']['received_at'], r['book']['levels'])
                        for r in db.execute("SELECT * FROM native_trading_offer WHERE venue='polymarket_us'")}

        async def check(books, disposition, *, used=False):
            await trader.flush_receipts('polymarket_us')
            proof = next(iter(books.values()))['receipts'][0]
            with self.connect() as db:
                row = db.execute('''SELECT facts,disposition,reason,last_stage,destinations,
                    (SELECT count(*) FROM receipt_audit_use WHERE receipts @> ARRAY[n.receipt_id]) links
                    FROM receipt_audit_native n JOIN receipt_audit_item i USING(receipt_id) WHERE n.receipt_id=%s''',
                    (proof['receipt_id'],)).fetchone()
            self.assertEqual(row['disposition'], disposition)
            self.assertEqual(row['facts']['requested_at'], proof['requested_at'])
            self.assertEqual(row['links'], 2 if used else 0)
            self.assertEqual({side['side'] for side in row['destinations']}, {'Long', 'Short'})
            current = heads()
            for side in row['destinations']:
                self.assertEqual(side['disposition'], disposition)
                self.assertEqual(side['revision'], current[side['offer_id']][0])
                if used:
                    self.assertEqual(side['ask'], current[side['offer_id']][2][0]['price'])
                    self.assertEqual(side['quantity'], current[side['offer_id']][2][0]['quantity'])
                    self.assertEqual(side['source_at'], books[side['offer_id']]['source_at'])
            return row

        await check(fresh, 'accepted', used=True)
        self.assertEqual({row[1] for row in heads().values()}, {AT.isoformat()})
        # A new collector must compare with committed SQL after restart.
        trader, _, now, _ = self.paired_market()

        def reread(label, *, source=AT, origin=AT):
            now[0] += timedelta(seconds=5)
            return {key: dict(book, source_at=source.isoformat(), received_at=now[0].isoformat(),
                receipts=[dict(book['receipts'][0], receipt_id='polymarket_us:'+label,
                               requested_at=now[0].isoformat(), received_at=now[0].isoformat(),
                               headers={'date': format_datetime(origin)})]) for key, book in fresh.items()}

        cached = reread('cached')
        self.assertTrue(await trader.save(cached))
        cached_result = await check(cached, 'superseded')
        self.assertEqual(cached_result['reason'], 'native_book_not_newer')
        self.assertEqual({row[1] for row in heads().values()}, {AT.isoformat()})

        renewed = reread('renewed', origin=now[0])
        self.assertTrue(await trader.save(renewed))
        await check(renewed, 'unchanged', used=True)
        prior = heads()
        self.assertEqual({row[1] for row in prior.values()}, {now[0].isoformat()})

        for problem, rejection in [('mismatch', 'native_identity_changed'), ('incomplete', 'book_unobserved')]:
            invalid = reread(problem, source=now[0], origin=now[0])
            for book in invalid.values():
                if problem == 'mismatch':
                    book['native_side'] = 'Short' if book['native_side'] == 'Long' else 'Long'
                else:
                    book.update(levels=[], complete=False)
            self.assertTrue(await trader.save(invalid))
            rejected = await check(invalid, 'rejected')
            self.assertEqual(rejected['reason'], rejection)
            self.assertEqual(heads(), prior)

        # A newer observation displaces just one waiting side. The other
        # side of the original physical response must still name its commit.
        first = reread('waiting', source=now[0], origin=now[0])
        cid = next(iter(first))
        newer = reread('newer', source=now[0], origin=now[0])
        async with trader._publication_slot(due=False):
            waiting = asyncio.create_task(trader.save(first))
            await asyncio.sleep(0)
            replacement = asyncio.create_task(trader.save({cid: newer[cid]}))
            await asyncio.sleep(0)
        self.assertTrue(all(await asyncio.gather(waiting, replacement)))
        await trader.flush_receipts('polymarket_us')
        receipt = 'polymarket_us:waiting'
        sections = report(ReceiptScope(AT, now[0], receipt=receipt), connector=self.connect)['sections']
        record, = sections['receipt']['rows']
        self.assertEqual((record['pending_count'], record['admission_disposition']), (0, 'mixed'))
        item, = sections['items']['rows']
        decisions = {r['offer_id']: r for r in item['destinations'] if r.get('kind') == 'offer'}
        self.assertEqual(decisions[cid]['reason'], 'replaced_before_calculation')
        self.assertEqual(decisions[cid]['disposition'], 'superseded')
        self.assertNotIn('revision', decisions[cid])
        other, = set(first) - {cid}
        self.assertEqual(decisions[other]['revision'], heads()[other][0])
        self.assertEqual({use['offer_id'] for use in sections['uses']['rows']}, {other})
