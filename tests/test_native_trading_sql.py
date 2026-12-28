"""Native offers never mutate acquired source quotes or frozen paper evidence."""

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import MagicMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from psycopg.types.json import Jsonb

from app.collection.native_trading import NativeTrading
from app.collection.native_trading_identity import native_event, record, expected
from app.comparison import fee_mode
from app.dashboard.request_guard import dashboard_guard
from app.dashboard.research_api import CatalogReads, mount
from app.storage import native_trading, native_trading_dashboard
from app.storage.store import stamp
from tests.latest_board_fixture import SOCKET
from tests.pregame_fixture import AT, PregameFixture, page
from tests.test_liquidity_execution import admitted


def native_book(db, at, *, source_event_id=None):
    if source_event_id is None:
        source = db.execute(
            "SELECT facts FROM current_event WHERE provider='sportsgameodds' LIMIT 1"
        ).fetchone()["facts"]
    else:
        source = db.execute(
            "SELECT facts FROM current_event WHERE provider='sportsgameodds' AND native_event_id=%s",
            (source_event_id,),
        ).fetchone()["facts"]
    event_id = f"native-{source_event_id}" if source_event_id else "native-fixture-event"
    event = native_event(
        "novig",
        event_id,
        source["competition"],
        source["scheduled_start"],
        {side: source[side] for side in ("home", "away")},
        {
            side: next(
                name
                for name, cid in source["participants"].items()
                if cid == source[side]
            )
            for side in ("home", "away")
        },
        proof={"fixture": "both-source-roles"},
    )
    row = record(
        "novig",
        event,
        "native-fixture-market",
        "native-fixture-outcome",
        "buy",
        "spread",
        "home",
        "-1.5",
        settlement={},
        main=False,
    )
    book = admitted((".25", 200000), league=source["competition"], line="-1.5")
    book.update(
        event_id=event["id"],
        market_id="native-fixture-market",
        outcome_id="native-fixture-outcome",
        native_side="buy",
        opposite_outcome_id="native-fixture-opposite",
        source_at=(at - timedelta(seconds=2)).isoformat(),
        received_at=at.isoformat(),
        valid_until=(at + timedelta(seconds=20)).isoformat(),
        _record=row,
        sequence=10,
    )
    book["contract"] = dict(book["contract"], **expected(row))
    return source, book


def exchange_book(db, at, venue, *, price=".25", size="1000"):
    _, book = native_book(db, at)
    record = book["_record"]
    record["event"].update(provider=venue, id=f"{venue}-event")
    record["quote"]["venue"] = venue
    record["quote"]["source"].update(provider=venue, native_event_id=record["event"]["id"])
    record["comparison_source_metadata"]["alternate"] = False
    model, rate = (
        ("kalshi_direct_taker_order", ".07") if venue == "kalshi"
        else ("polymarket_us_standard_taker_bound", ".11")
    )
    book.update(
        event_id=record["event"]["id"], venue=venue, payout_usd="1", quantity_increment=".01",
        levels=[dict(price=price, quantity=size)], price_bands=[[".01", ".99", ".01"]],
        fee=dict(model=model, coefficient=rate, schedule_revision="reviewed-fixture"),
    )
    book["contract"].update(expected(record))
    return book


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class NativeTradingSQL(PregameFixture):
    async def test_independent_exchange_batches_share_only_the_reader_fence(self):
        from threading import Barrier
        from app.storage.native_trading import PUBLICATION_LOCK, EXCHANGE_LOCKS, SERIAL_REQUIRED

        at = stamp(AT)
        with self.connect() as db:
            self.ingest(db, page())
            books = {venue: exchange_book(db, at, venue) for venue in EXCHANGE_LOCKS}
            for book in books.values():
                book['scheduled_start'] = (at+timedelta(minutes=25)).isoformat()
            worker = NativeTrading(None, connector=self.connect, now=lambda: at)
            worker.enabled = lambda *args: True
            worker._publication_pauses = lambda db: set()
            # Both transactions must enter before either returns. A competing
            # maintenance writer and either same-venue writer must stay out.
            together = Barrier(2, timeout=5)
            publish = native_trading.publish
            def overlap(connection, observations, **options):
                if options.get('exchange'):
                    together.wait()
                    with self.connect() as probe, probe.transaction():
                        for key in (PUBLICATION_LOCK, *EXCHANGE_LOCKS.values()):
                            self.assertFalse(probe.execute(
                                'SELECT pg_try_advisory_xact_lock(%s) acquired', (key,)).fetchone()['acquired'])
                    together.wait()
                return publish(connection, observations, **options)

            with patch.object(native_trading, 'publish', side_effect=overlap):
                self.assertTrue(all(await asyncio.gather(*(worker.save({v:b}) for v,b in books.items()))))
            self.assertEqual({r['venue'] for r in db.execute("SELECT venue FROM native_trading_offer")}, set(books))
            self.assertFalse(worker.active_exchanges)
            with patch.object(native_trading, 'SNAPSHOT_BUDGET', 1):
                result = worker.write({'kalshi':books['kalshi']}, exchange='kalshi')
                self.assertEqual(result['reason'], SERIAL_REQUIRED)
            with self.assertRaisesRegex(ValueError, "exchange_publication_scope"):
                publish(db, books, at=at, exchange='kalshi')

    async def test_restart_reads_only_in_scope_active_pregame_windows_not_stored_books(self):
        at = stamp(AT)
        with self.connect() as db:
            self.ingest(db, page())
            books = {venue: exchange_book(db, at, venue) for venue in ("kalshi", "polymarket_us")}
            with patch("app.storage.native_trading.reference",
                       return_value=(None, None, "reference_exact_pair_unavailable")):
                self.assertEqual(native_trading.publish(db, books, at=at)["published"], 2)
            kickoff = stamp(books["kalshi"]["_record"]["event"]["scheduled_start"])
            trader = NativeTrading(None, connector=self.connect)
            venues = list(books)
            self.assertEqual(trader._restart_hints(at, venues, ["NBA"], {"spread"}),
                             {("NBA", kickoff): {(venue, book["event_id"]) for venue, book in books.items()}})
            self.assertFalse(trader._restart_hints(at, venues, ["NFL"], {"spread"}))
            self.assertFalse(trader._restart_hints(at, venues, ["NBA"], {"total"}))
            self.assertFalse(trader._restart_hints(kickoff, venues, ["NBA"], {"spread"}))
            self.assertFalse(trader._restart_hints(kickoff - timedelta(days=1), venues, ["NBA"], {"spread"}))
            db.execute("UPDATE native_trading_offer SET active=false WHERE venue='kalshi'")
            self.assertFalse(trader._restart_hints(at, ["kalshi"], ["NBA"], {"spread"}))
            self.assertEqual(trader._restart_hints(at, venues, ["NBA"], {"spread"}),
                             {("NBA", kickoff): {("polymarket_us", books["polymarket_us"]["event_id"])}})
            self.assertFalse(trader.bindings or trader.attempted)

    async def test_wide_projection_reuses_only_reference_free_snapshots(self):
        """Mutable heads, pending references, closure and new prices win without a wake."""
        at = stamp(AT)
        cache = {}
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            books = {venue: exchange_book(db, at, venue) for venue in ("kalshi", "polymarket_us")}
            with patch("app.storage.native_trading.reference",
                       return_value=(None, None, "reference_exact_pair_unavailable")):
                self.assertEqual(native_trading.publish(db, books, at=at)["published"], 2)

            def same(when, stake="25"):
                options = dict(at=when, until=when+native_trading.HORIZON,
                               view="upcoming", worktable=True, min_depth_usd=stake)
                fresh = native_trading.dashboard(db, **options)
                result = native_trading.dashboard(db, **options, snapshot_cache=cache)
                self.assertEqual(result, fresh)
                return result

            original = same(at)
            self.assertEqual(len(cache), 2)
            first = original["rows"][0]
            first["liquidity"]["fee_mode"]["enabled"] = False
            first["display"]["posted_odds"] = "mutated"
            self.assertNotEqual(same(at)["rows"][0]["display"]["posted_odds"], "mutated")
            same(at, "500")
            db.execute("UPDATE native_trading_offer SET active=false WHERE venue='kalshi'")
            self.assertEqual(same(at)["valuation_coverage"]["priced"], 1)
            db.execute("UPDATE native_trading_offer SET active=true WHERE venue='kalshi'")
            with patch.object(native_trading_dashboard, "_CACHE_VIEW_BYTES", 0):
                same(at)
                self.assertFalse(cache)
            same(at)

            db.execute("""INSERT INTO native_trading_reference_pending
                (event_id, revision, received_at, receipt_sha256)
                SELECT native_event_id, repeat('a',64), %s, repeat('b',64) FROM current_event
                WHERE provider='sportsgameodds'""", (at,))
            same(at)
            self.assertFalse(cache)
            db.execute("DELETE FROM native_trading_reference_pending")
            same(at)
            self.assertEqual(len(cache), 2)

            now = at + timedelta(seconds=1)
            updated = dict(books["kalshi"], sequence=11, received_at=now.isoformat(),
                           source_at=now.isoformat(), levels=[dict(price=".27", quantity="1000")])
            self.assertEqual(native_trading.publish(db, {"kalshi": updated}, at=now)["published"], 1)
            self.assertEqual(same(now)["valuation_coverage"]["modeled"], 1)
            self.assertEqual(len(cache), 1)
            same(now)
            self.assertEqual(same(now + timedelta(hours=1))["valuation_coverage"]["modeled"], 0)
            db.execute("""UPDATE current_event SET facts=jsonb_set(facts,'{status}','{"live":true}'::jsonb)
                          WHERE provider='sportsgameodds'""")
            self.assertEqual(same(now)["rows"], [])

    async def test_interrupted_reference_retains_dated_model_without_eligibility(self):
        from app.dashboard.dashboard_snapshot import _apply_deadlines

        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            venues = ("kalshi", "polymarket_us")
            books = {venue: exchange_book(db, at, venue) for venue in venues}
            self.assertEqual(native_trading.publish(db, books, at=at)["published"], 2)
            live = native_trading_dashboard.current_offers(db, at=at, observed=True)
            self.assertEqual({mark["quote"]["venue"] for mark in live}, set(venues))

            def assert_dated(quote):
                self.assertEqual(quote["reference_status"], "last_known")
                self.assertIsNone(quote["calculation"]["net_ev_ratio"])
                self.assertEqual(quote["last_calculation"]["target_profit_usd"], "25")
                self.assertEqual(stamp(quote["last_calculation"]["calculated_at"]), at)
                self.assertIsNone(quote["liquidity"]["modeled_net_ev"])
                self.assertFalse(quote["liquidity"]["qualifies"])
                self.assertFalse(quote["liquidity"]["eligible"])
                self.assertFalse((quote.get("dashboard_depth") or {}).get("qualifies"))

            for mark in live:
                self.assertTrue(mark["quote"]["liquidity"]["qualifies"])
                assert_dated(_apply_deadlines(mark["quote"], at, interrupted="reference_source_interrupted"))
            db.execute("""INSERT INTO current_row_state(kind,identity,state,received_at)
                VALUES('source','sportsgameodds','{"state":"unavailable"}',%s)
                ON CONFLICT(kind,identity) DO UPDATE SET state=excluded.state""", (at.isoformat(),))
            marks = native_trading_dashboard.current_offers(db, at=at, observed=True)
            self.assertEqual(len(marks), 2)
            for mark in marks:
                self.assertFalse(mark["executable"])
                self.assertIsNone(mark["reference"])
                row = mark["quote"]
                assert_dated(row)
                query = dict(offer_id=row["id"], market_id=row["market_id"], pull_id=row["pull_id"],
                             revision=row["revision"])
                for extra in [{}, dict(target_profit_usd="25")]:
                    detail = native_trading.detail(db, dict(query, **extra), at=at)
                    self.assertFalse(detail["liquidity"]["qualifies"])
                    self.assertIsNone(detail["liquidity"]["modeled_net_ev"])
                for worktable in (False, True):
                    result = native_trading.dashboard(
                        db, at=at, until=at + native_trading.HORIZON, venue=row["venue"],
                        view="upcoming", live_projection=True, worktable=worktable,
                    )
                    (quote,) = result["rows"]
                    assert_dated(quote)
                    self.assertFalse(result.get("positive_offers"))

    async def test_exact_net_win_parity_and_working_head_refresh(self):
        from decimal import Decimal

        from app.comparison.net_win import VERSION
        from app.dashboard import data_flow_audit as audit
        from app.dashboard.data_upcoming import _venue_line

        at = stamp(AT)
        later = at + timedelta(seconds=1)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            books = {venue: exchange_book(db, at, venue) for venue in ("kalshi", "polymarket_us")}
            self.assertEqual(native_trading.publish(db, books, at=at)["published"], 2)

            def show(venue, when=at, **filters):
                return native_trading.dashboard(
                    db, at=when, until=when + native_trading.HORIZON, venue=venue, **filters
                )["rows"]

            for venue, book in books.items():
                head = db.execute(
                    """SELECT o.id,o.net_ev,s.payload FROM native_trading_offer o
                       JOIN native_trading_snapshot s ON s.id=o.snapshot_id WHERE o.venue=%s""",
                    (venue,),
                ).fetchone()
                payload = head["payload"]
                row = payload["row"]
                depth = row["liquidity"]
                self.assertEqual(depth["version"], VERSION)
                self.assertTrue(depth["qualifies"])
                ev = depth["modeled_net_ev"]
                ratio = Fraction(ev)
                self.assertEqual(head["net_ev"], Decimal(ratio.numerator) / Decimal(ratio.denominator))
                self.assertEqual(payload["dashboard_depth"]["modeled_net_ev"], ev)
                self.assertEqual(payload["dashboard_calculation"], row["calculation"])
                for filters in [{}, dict(min_depth_usd="100"), dict(view="upcoming"), dict(view="fresh")]:
                    (view,) = show(venue, **filters)
                    self.assertEqual(view["revision"], row["revision"])
                    self.assertEqual(view["calculation"]["net_ev_ratio"], ev)
                (mark,) = native_trading_dashboard.current_offers(db, at=at, ids=[row["id"]], observed=True)
                self.assertEqual(_venue_line(mark)["ev"], ev)
                query = dict(offer_id=row["id"], market_id=row["market_id"], pull_id=row["pull_id"],
                             revision=row["revision"])
                opened = native_trading.detail(db, query, at=at)
                self.assertEqual(opened["liquidity"]["modeled_net_ev"], ev)
                with patch("app.storage.native_trading_dashboard.projection", side_effect=AssertionError):
                    checked = native_trading.detail(db, dict(query, target_profit_usd="25"), at=later)
                self.assertEqual(checked["liquidity"]["as_of"], depth["as_of"])
                self.assertEqual(checked["liquidity"]["modeled_net_ev"], ev)
                for custom in [dict(amount="25"), dict(target_profit_usd="50")]:
                    result = native_trading.detail(db, dict(query, **custom), at=at, stake="25")
                    self.assertTrue(result["liquidity"]["custom_preview"])
                    self.assertEqual(result["preview_offer"]["calculation"]["net_ev_ratio"], ev)
                    self.assertEqual(result["preview_offer"]["revision"], row["revision"])
                scope = audit.Scope(at, later, source=venue, offer=head["id"], limit=1)
                (replay,) = audit._section(db, audit._OFFERS, scope)["rows"]
                self.assertEqual(audit._book_replay(db, row["revision"], replay)["state"], "matches")

                # Migration fences old heads until an accepted new venue image.
                db.execute("UPDATE native_trading_offer SET active=false,net_ev=NULL WHERE id=%s", (head["id"],))
                refresh = {head["id"]: book}
                self.assertEqual(native_trading.publish(db, refresh, at=later, reference_only=True)["published"], 0)
                self.assertFalse(show(venue, later))
                replacement = dict(book, received_at=later.isoformat(), source_at=later.isoformat(), sequence=11,
                                   levels=[dict(price=".25", quantity="1"), dict(price=".26", quantity="500")])
                self.assertEqual(native_trading.publish(db, {head["id"]: replacement}, at=later)["published"], 1)
                (thin,) = show(venue, later, view="upcoming")
                self.assertNotEqual(thin["revision"], row["revision"])
                self.assertEqual(thin["calculation"]["net_ev_ratio"], ev)
                self.assertEqual(thin["liquidity"]["best_level_quantity"], "1")
                self.assertFalse(thin["liquidity"]["full_size_supported"])
                self.assertTrue(thin["liquidity"]["qualifies"])
                (ranked,) = show(venue, later, min_depth_usd=".25")
                self.assertEqual(ranked["calculation"]["net_ev_ratio"], ev)
                frozen = native_trading.detail(db, query, at=later, frozen=True)
                self.assertEqual(frozen["liquidity"], depth)

            fee_mode.set_enabled(db, False)
            for venue in books:
                (blocked,) = show(venue, later, view="upcoming")
                self.assertIsNone(blocked["calculation"]["net_ev_ratio"])
                self.assertFalse(blocked["liquidity"]["qualifies"])

    async def test_worktable_verdict_matches_exact_member_read_on_same_inputs(self):
        from tests.novig_paper_fixture import production_receipt

        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            _, first = native_book(db, at)
            second = deepcopy(first)
            second["market_id"] = "another-market"
            second["_record"]["quote"]["source"]["native_market_id"] = second["market_id"]
            second["contract"].update(expected(second["_record"]))
            books = {native_trading.contract_id(book["_record"]): production_receipt(book)
                     for book in (first, second)}
            native_trading.publish(db, books, at=at)

            def read(worktable):
                rows, *_ = native_trading_dashboard._current_market_heads(
                    db, parameters=dict(at=at, until=at + native_trading.HORIZON, show_all=False,
                                        show_upcoming=True, qualified=True, fresh_only=False, sort_age=False,
                                        sport=None, family=None, venue=None, pins=[]),
                    at=at, timings={}, observed=True, worktable=worktable, by_member=not worktable,
                )
                return {row["id"]: {key: row[key] for key in (
                    "reference_keys", "reference_checked_at", "reference_current", "reference_changed",
                    "valuation_gap", "quote_authority", "net_ev",
                )} for row in rows if row["id"] in books}

            initial = read(True)
            self.assertEqual(initial, read(False))
            self.assertEqual(initial.keys(), books.keys())
            refs = [value["reference_keys"] for value in initial.values()]
            self.assertEqual(refs[0], refs[1])
            identity = refs[0][0][0]
            with db.transaction(force_rollback=True):
                db.execute("""UPDATE native_trading_snapshot SET payload=jsonb_set(
                    payload,'{reference,required_input_prices,0,input_id}','false')
                    WHERE offer_id=ANY(%s)""", (list(books),))
                for value in read(False).values():
                    self.assertEqual(value["reference_keys"], refs[0][1:])
                    self.assertIsNone(value["reference_checked_at"])
            # Both screens now share the witness query. Independently pin
            # withdrawal, supersession and missing-confirmation semantics.
            for change, current, changed in (
                ("facts=jsonb_set(facts,'{available}','false')", False, False),
                ("facts=jsonb_set(facts,'{provider_available}','false')", False, False),
                ("facts=jsonb_set(facts,'{price_american}','305')", True, True),
                ("checked_order=received_order+9999, checked_receipt_sha256=repeat('a',64)", True, False),
                ("is_current=false", True, False),
            ):
                with self.subTest(change=change), db.transaction(force_rollback=True):
                    self.assertEqual(db.execute(
                        f"UPDATE sgo_quote_revision SET {change} WHERE id=%s AND is_current",
                        (identity,)).rowcount, 1)
                    updated = read(True)
                    self.assertEqual(updated, read(False))
                    self.assertNotEqual(initial, updated)
                    for value in updated.values():
                        self.assertEqual(value["reference_current"], current)
                        self.assertEqual(value["reference_changed"], changed)
                        self.assertIsNone(value["reference_checked_at"])
            self.assertEqual(db.execute(
                """INSERT INTO sgo_line_presence
                       (quote_id,event_id,bookmaker_id,odd_id,last_seen,scope_received,superseded_at)
                   SELECT id,event_id,bookmaker_id,facts->>'odd_id',received_order,received_order,received_order
                   FROM sgo_quote_revision WHERE id=%s AND is_current
                   ON CONFLICT (quote_id) DO UPDATE SET superseded_at=excluded.superseded_at""", (identity,)
            ).rowcount, 1)
            withdrawn = read(True)
            self.assertEqual(withdrawn, read(False))
            self.assertTrue(all(not value["reference_current"] for value in withdrawn.values()))

    async def test_novig_ask_keeps_its_fee_and_rank_without_restoring_execution(self):
        from app.collection.novig_experiment_depth import _fee
        from app.dashboard.dashboard_snapshot import DEFAULT_VIEW, DashboardSnapshot
        from tests.novig_paper_fixture import production_receipt
        from tests.test_execution_framework import PHASE_TERMS

        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            _, book = native_book(db, at)
            book.update(levels=[dict(price="0.5", quantity="200000")],
                        fee=_fee(PHASE_TERMS, at, dashboard=True),
                        valid_until=(at + timedelta(seconds=5)).isoformat())
            native_trading.publish(db, {"original": production_receipt(book)}, at=at)

            def read(now):
                packet = native_trading.dashboard(db, at=now, until=now + native_trading.HORIZON,
                                                  view="upcoming", worktable=True, include_schedule=False)
                return DashboardSnapshot(dict(packet, read_at=now.isoformat()))

            board = read(at)
            live, = board.select(None, None, None, **DEFAULT_VIEW)["rows"]
            self.assertEqual(live["liquidity"]["modeled_fee_usd"], "0.36945")
            expired = at + timedelta(seconds=5)
            for snapshot in (board, read(expired)):
                packet = snapshot.select(None, None, None, at=expired, **DEFAULT_VIEW)
                self.assertEqual(packet["live_total"], 1)
                self.assertEqual(packet["positive_offers"], [])  # Negative EV remains ranked.
                saved, = packet["rows"]
                self.assertFalse(saved["quote_authority"]["eligible"])
                self.assertEqual(saved["calculation"], live["calculation"])
                self.assertEqual(saved["dashboard_depth"], live["liquidity"])
                self.assertEqual(saved["saved_price"]["revision"], live["revision"])
                basis = saved["saved_price"]["fee_basis"]
                self.assertEqual(basis["intended_stake_usd"], "25")
                self.assertEqual(basis["modeled_fee_usd"], "0.36945")
                self.assertEqual(basis["modeled_stake_usd"], "24.99945")
                self.assertEqual(basis["modeled_win_profit_usd"], "24.26055")
                self.assertNotIn("eligible", basis)

    async def test_novig_overlay_only_skips_expired_unchanged_book_and_reference(self):
        from app.dashboard.dashboard_snapshot import DashboardSnapshot
        from tests.novig_paper_fixture import production_receipt

        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            _, book = native_book(db, at)
            book["valid_until"] = (at + timedelta(seconds=5)).isoformat()
            native_trading.publish(db, {"original": production_receipt(book)}, at=at)

            def read(seconds, previous=None):
                now = at + timedelta(seconds=seconds)
                packet = native_trading.dashboard(
                    db, at=now, until=now + native_trading.HORIZON, venue="novig",
                    view="upcoming", worktable=True, include_schedule=False, recent_novig=True,
                    previous_novig=(previous.packet["fee_mode"], previous.expired_novig_generations())
                    if previous else None,
                )
                snapshot = DashboardSnapshot(dict(packet, read_at=now.isoformat()))
                if previous:
                    snapshot.retain_novig(previous, keep_removals_since=at)
                self.assertNotIn("novig_generations", snapshot.packet)
                return snapshot

            live = read(1)
            self.assertFalse(live.expired_novig_generations())
            expired = read(5, live)
            self.assertEqual(len(expired.expired_novig_generations()), 1)
            retained = read(6, expired)
            self.assertEqual(retained.novig_reads, expired.novig_reads)
            self.assertEqual(retained.groups, expired.groups)
            row = retained.groups[0][0][0]
            db.execute("""INSERT INTO native_trading_reference_pending
                (event_id,revision,received_at,receipt_sha256) VALUES (%s,%s,%s,%s)
                ON CONFLICT(event_id) DO UPDATE SET revision=excluded.revision""",
                (row["source_event_id"], "c" * 64, at, "d" * 64))
            revoked = read(7, retained)
            self.assertEqual(revoked.novig_reads[row["id"]], revoked.at)
            self.assertIsNone(revoked.groups[0][0][0]["display"]["fair_odds"])

            # The delayed writer chose its publication clock before the last
            # overlay. The newer sequence changes only depth at the same ask.
            later = at + timedelta(seconds=3)
            changed = dict(book, received_at=later.isoformat(), sequence=11,
                           source_at=later.isoformat(), valid_until=(later + timedelta(seconds=5)).isoformat(),
                           levels=[dict(book["levels"][0], quantity="55000")])
            native_trading.publish(db, {"changed": production_receipt(changed)}, at=later)
            new = read(7.5, revoked)
            offer = new.groups[0][0][0]
            self.assertNotEqual(offer["revision"], row["revision"])
            self.assertEqual(offer["book_sequence"], 11)
            self.assertEqual(offer["saved_price"]["observed_quantity"], "55000")

    async def test_exact_quote_commits_before_separate_prune_and_identity_maintenance(self):
        from threading import Event

        from app.storage.native_trading_sgo_publication import queue_identity
        from app.storage.store import hashed
        from tests.novig_paper_fixture import production_receipt, running_sources

        def clear_runtime():
            with self.connect() as db:
                db.execute("DELETE FROM public.data_runtime")

        # The other native publication fixtures exercise a writer without a persisted owner.
        self.addCleanup(clear_runtime)
        clear_runtime()
        at = stamp(AT)
        monitor_idle = Event()
        monitor_idle.set()
        protected = [False]
        owner = SimpleNamespace(
            service=SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set(), runtime_id='fixture',
                                    sink=SimpleNamespace(sgo_monitor_admission_idle=monitor_idle)),
            _near_checkpoint=lambda: protected[0],
        )
        worker = NativeTrading(owner, connector=self.connect, now=lambda: at)
        with self.connect() as db:
            fixture = page()
            self.ingest(db, fixture)
            _, book = native_book(db, at)
            event_id = fixture['data'][0]['eventID']
            running_sources(db, at)
            queue_identity(db, event_id, kind='fixture_identity', observed_at=at, revision=hashed(event_id))

            def pending():
                return db.execute("SELECT kind FROM public.native_trading_identity_pending WHERE event_id=%s",
                                  (event_id,)).fetchall()

            db.execute("LISTEN " + native_trading.DASHBOARD_UPDATES_CHANNEL)
            self.assertTrue(await worker.save({'first-book': production_receipt(book)}))
            head = db.execute("SELECT id,snapshot_id,book FROM public.native_trading_offer").fetchone()
            self.assertIsNotNone(head)
            self.assertEqual(head['book']['sequence'], 10)
            notices = list(db.notifies(timeout=1, stop_after=1))
            self.assertTrue(any(head['snapshot_id'] in notice.payload for notice in notices), notices)
            self.assertTrue(pending())
            self.assertIsNone(worker.last_pruned)

            with db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
                self.assertIs(worker._write_maintenance(), False)
            monitor_idle.clear()
            self.assertIs(worker._write_maintenance(), False)
            monitor_idle.set()
            protected[0] = True
            self.assertTrue(worker._maintenance_window_open())
            protected[0] = False
            db.execute("UPDATE public.data_runtime SET global_stopped=true,dispatch=false WHERE singleton")
            self.assertIsNone(worker._write_maintenance())
            self.assertIsNone(worker.last_pruned)
            db.execute("""UPDATE public.data_runtime SET global_stopped=false,dispatch=true,
                          paused_sources='["sportsgameodds"]' WHERE singleton""")
            self.assertEqual(worker._write_maintenance()['published'], 0)
            self.assertEqual(worker.last_pruned, at)
            self.assertIsNone(worker._write_maintenance())
            self.assertTrue(pending())

            db.execute("UPDATE public.data_runtime SET paused_sources='[]' WHERE singleton")
            maintenance = worker._write_maintenance()
            self.assertIsNotNone(maintenance)
            self.assertEqual(worker.last_identity_policy_check, at)
            self.assertEqual(pending(), [])
            self.assertIsNone(worker._write_maintenance())
            saved = db.execute("SELECT book FROM public.native_trading_offer WHERE id=%s", (head['id'],)).fetchone()
            self.assertEqual(saved['book'], head['book'])

    async def test_stream_gap_scan_uses_publication_fence_without_holding_it(self):
        from contextlib import contextmanager

        scanned = []

        @contextmanager
        def observed_connection():
            with self.connect() as db:
                execute = db.execute

                def inspect(query, args):
                    if 'NULL::timestamptz lost_at' in query:
                        with self.connect() as writer, writer.transaction():
                            scanned.append(writer.execute("SELECT pg_try_advisory_xact_lock(%s) AS acquired",
                                (native_trading.PUBLICATION_LOCK,)).fetchone()["acquired"])
                    return execute(query, args)

                with patch.object(db, 'execute', side_effect=inspect):
                    yield db

        worker = NativeTrading(None, connector=observed_connection, now=lambda: stamp(AT))
        with self.connect() as predecessor, predecessor.transaction():
            predecessor.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
            self.assertIsNone(worker._stream_gap_rows({}, startup=True, runtime_id='fixture'))
        with self.connect() as predecessor, predecessor.transaction():
            predecessor.execute("SELECT pg_advisory_xact_lock_shared(%s)", (native_trading.PUBLICATION_LOCK,))
            predecessor.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.EXCHANGE_LOCKS['polymarket_us'],))
            self.assertIsNone(worker._stream_gap_rows({'old': stamp(AT)}, startup=False, runtime_id='fixture'))
        self.assertEqual(scanned, [])
        self.assertEqual(worker._stream_gap_rows({}, startup=True, runtime_id='fixture'), {})
        self.assertEqual(scanned, [True])

    async def test_gap_before_snapshot_fences_only_the_replaced_subscription(self):
        from app.storage.availability import interrupted_images
        from app.comparison.native_observation import PMUS_STREAM

        at = stamp(AT)
        activity = {'lost_stream_subscriptions': ['retired']}
        depth = dict(feed_activity={'polymarket_us': activity})
        status = dict(background_work=dict(progress=dict(dashboard_depth=depth)))
        payloads = [dict(book=dict(venue='polymarket_us', received_at=at.isoformat(),
                                   receipts=[dict(source=source, subscription_id=subscription)]))
                    for source, subscription in ((PMUS_STREAM, 'retired'), (PMUS_STREAM, 'live'),
                                                 (None, 'retired'))]
        with self.connect() as db, db.transaction(force_rollback=True):
            db.execute("""INSERT INTO data_runtime
                (runtime_id,owner_pid,started_at,heartbeat_at,state,config,source_status,dispatch,
                 status,fingerprint,paused_sources,global_stopped)
                VALUES ('depth-gap',1,%s,%s,'running','{}','{}',true,%s,'fixture','[]',false)""",
                (at, at, Jsonb(status)))
            self.assertEqual(interrupted_images(db, payloads, at), {0})
            activity['last_stream_gap_at'] = at.isoformat()
            db.execute("UPDATE data_runtime SET status=%s WHERE singleton", (Jsonb(status),))
            self.assertEqual(interrupted_images(db, payloads, at), {0, 1})

    async def test_exact_line_role_uses_book_flags_even_at_standard_juice(self):
        def pair(book, alternate):
            return [dict(venue=book, event_id="event", side=side, alternate=alternate, price_american=odds)
                    for side, odds in (("home", -105), ("away", -115))]

        alternate = pair("caesars", True)
        main = pair("draftkings", False)
        cases = [
            (dict(required_input_prices=alternate, prices=alternate), "alternate"),
            (dict(required_input_prices=alternate + main, prices=alternate), "main"),
            (dict(prices=main), "main"),
            (dict(prices=[alternate[0], main[1]]), None),
            (dict(prices=[alternate[0], alternate[0]]), None),
            (dict(prices=pair("fanduel", None)), None),
        ]
        projection = native_trading_dashboard._sportsbook_line_role("saved.reference")
        with self.connect() as db:
            for reference, role in cases:
                with self.subTest(reference=reference):
                    self.assertEqual(db.execute(
                        f"SELECT {projection} AS role FROM (SELECT %s::jsonb AS reference) saved",
                        (Jsonb(reference),),
                    ).fetchone()["role"], role)

    async def test_ordinary_rest_turn_recovers_exact_kalshi_offer_through_markets(self):
        from email.utils import format_datetime

        import httpx

        from app.collection.current_policy import DEFAULT
        from app.collection.native_experiment_depth import NativeExperimentDepth
        from app.storage.current_rows import contract_id

        at = stamp(AT)
        with self.connect() as db:
            self.ingest(db, page())
            _, seed = native_book(db, at)
        local = seed['_record']
        local['event'].update(provider='kalshi', id='fixture-kalshi')
        local['quote'].update(venue='kalshi')
        local['quote']['source'].update(provider='kalshi', native_event_id='fixture-kalshi',
            native_market_id='fixture-spread', native_outcome_id='yes', native_side='yes')
        binding = dict(seed, venue='kalshi', event_id='fixture-kalshi', market_id='fixture-spread',
            outcome_id='yes', native_side='yes', opposite_outcome_id='no', route='fixture-spread',
            levels=[], complete=False, receipts=[], source_at=None, received_at=None, sequence=None,
            contract=dict(seed['contract'], **expected(local)))
        cid = contract_id(local)
        owner = SimpleNamespace(service=SimpleNamespace(config=DEFAULT, dispatch=True,
            globally_stopped=False, paused_sources=[]), _near_checkpoint=lambda: False)
        trader = NativeTrading(owner, connector=self.connect, now=lambda: at)
        trader.bindings = {cid: binding}
        pools = []
        requests = []

        def client_factory(venue):
            generation = pools.count(venue)
            pools.append(venue)

            def serve(request):
                assert venue == 'kalshi'
                requests.append((generation, request.url.params.get_list('tickers')))
                if generation == 0 and len(requests) > 1:
                    raise httpx.PoolTimeout('disposable stuck pool', request=request)
                bid = '.75' if generation == 0 else '.68'
                depth = {'yes_dollars': [['.12', '900']], 'no_dollars': [[bid, '750']]}
                return httpx.Response(200, headers={'Date': format_datetime(at, usegmt=True)},
                    json={'orderbooks': [dict(ticker='fixture-spread', orderbook_fp=depth)]})

            return httpx.AsyncClient(transport=httpx.MockTransport(serve))

        def frame():
            with self.connect() as db:
                stored = db.execute('SELECT snapshot_id,book FROM native_trading_offer WHERE id=%s',
                                    (cid,)).fetchone()
                packet = native_trading.dashboard(db, at=at, until=at + native_trading.HORIZON,
                    view='upcoming', live_projection=True)
            offer = next(quote for row in packet['rows'] for quote in (row, *row['other_quotes'])
                         if quote['id'] == cid)
            self.assertEqual(stored['snapshot_id'], offer['revision'])
            return offer, stored['book']

        async with NativeExperimentDepth(client_factory=client_factory, now=lambda: at) as native:
            async def ordinary():
                await trader.publish_exchange_books(native, None, {cid: binding}, {},
                                                     at + timedelta(seconds=6))

            await ordinary()
            old, stale_book = frame()
            self.assertEqual(stale_book['levels'][0]['price'], '1/4')
            for _ in range(2):
                at += timedelta(seconds=8)
                await ordinary()
                self.assertEqual(frame()[0]['revision'], old['revision'])
            lane = trader.progress['quote_lanes']['kalshi_rest']
            self.assertEqual(lane['state'], 'recovering')
            self.assertEqual(pools.count('kalshi'), 2)
            self.assertEqual(pools.count('polymarket_us'), 1)
            at += timedelta(seconds=8)
            await ordinary()
            fresh, book = frame()
            # A delayed batch from the earlier pool cannot move the head back.
            await trader.save({cid: dict(stale_book, _record=local)})
            self.assertEqual(frame()[0]['revision'], fresh['revision'])

        self.assertEqual(requests, [(0, ['fixture-spread'])] * 3 + [(1, ['fixture-spread'])])
        self.assertNotEqual(fresh['revision'], old['revision'])
        self.assertEqual(book['levels'][0]['price'], '8/25')
        self.assertEqual(book['receipts'][0]['receipt_id'], lane['response_receipt_id'])
        self.assertEqual(fresh['revision'], lane['latest_revision'])
        self.assertEqual(lane['state'], 'receiving')

    async def test_distant_identity_renewal_restores_execution_for_same_book(self):
        from email.utils import format_datetime

        import httpx

        from app.collection.current_policy import DEFAULT
        from app.collection.native_experiment_depth import NativeExperimentDepth
        from app.storage.current_rows import contract_id

        at = stamp(AT)
        kickoff = at + timedelta(hours=21)
        feed = page()
        feed["data"][0]["status"]["startsAt"] = kickoff.isoformat()
        with self.connect() as db:
            self.ingest(db, feed)
            fee_mode.set_enabled(db, False)
            _, seed = native_book(db, at)
        record = seed["_record"]
        record["event"].update(provider="kalshi", id="distant-kalshi")
        record["quote"].update(venue="kalshi")
        record["quote"]["source"].update(
            provider="kalshi", native_event_id="distant-kalshi", native_market_id="distant-spread",
            native_outcome_id="yes", native_side="yes",
        )
        market_id = "distant-spread"
        expired = at - timedelta(seconds=2)
        binding = dict(seed, venue="kalshi", event_id="distant-kalshi", market_id=market_id,
                       outcome_id="yes", native_side="yes", opposite_outcome_id="no", route=market_id,
                       levels=[], complete=False, receipts=[], source_at=None, received_at=None,
                       sequence=None, contract=dict(seed["contract"], **expected(record)),
                       terms_valid_until=expired.isoformat())
        cid = contract_id(record)
        owner = SimpleNamespace(service=SimpleNamespace(config=DEFAULT, dispatch=True,
            globally_stopped=False, paused_sources=[]), _near_checkpoint=lambda: False)
        trader = NativeTrading(owner, connector=self.connect, now=lambda: at)
        trader.bindings = {cid: binding}

        def serve(request):
            self.assertEqual(request.url.params.get_list("tickers"), [market_id])
            depth = {"yes_dollars": [[".12", "900"]], "no_dollars": [[".75", "750"]]}
            return httpx.Response(200, headers={"Date": format_datetime(at, usegmt=True)},
                json={"orderbooks": [dict(ticker=market_id, orderbook_fp=depth)]})

        def current():
            with self.connect() as db:
                offer, = native_trading_dashboard.current_offers(db, at=at, ids=[cid], exact=True)
                return offer

        async with NativeExperimentDepth(
            client_factory=lambda venue: httpx.AsyncClient(transport=httpx.MockTransport(serve)),
            now=lambda: at,
        ) as native:
            async def ordinary():
                await trader.publish_exchange_books(native, None, trader.bindings, {},
                                                     at + timedelta(seconds=6))

            await ordinary()
            original = current()
            self.assertEqual(stamp(original["payload"]["book"]["valid_until"]), expired)
            self.assertFalse(original["executable"])
            self.assertIsNotNone(original["reference"])
            at += timedelta(seconds=8)
            deadline = at + timedelta(seconds=9)
            dispatched = asyncio.Event()

            async def renew(_, client, league, offers, *, cutoff, products, discover_window):
                self.assertIs(client, native)
                self.assertEqual(league, record["event"]["competition"])
                self.assertEqual(discover_window, (kickoff, kickoff + timedelta(milliseconds=1)))
                dispatched.set()
                return {cid: dict(binding, terms_valid_until=deadline.isoformat())}

            with patch("app.collection.native_trading.Catalog.read", new=renew):
                refresh = asyncio.create_task(trader.refresh_identity(None, native, "kalshi"))
                try:
                    await asyncio.wait_for(dispatched.wait(), timeout=3)
                    self.assertEqual(stamp(trader.bindings[cid]["terms_valid_until"]), deadline)
                finally:
                    refresh.cancel()
                    await asyncio.gather(refresh, return_exceptions=True)
            await ordinary()

        renewed = current()
        self.assertTrue(renewed["executable"])
        self.assertEqual(renewed["state"]["execution_valid_until"], deadline)
        self.assertEqual(renewed["payload"]["book"]["levels"], original["payload"]["book"]["levels"])
        self.assertNotEqual(renewed["snapshot_id"], original["snapshot_id"])
        with self.connect() as db:
            saved = db.execute("SELECT payload FROM native_trading_snapshot WHERE id=%s",
                               (original["snapshot_id"],)).fetchone()["payload"]
            self.assertEqual(saved, original["payload"])
        at = deadline
        self.assertFalse(current()["executable"])

    def _publish_http_and_stream_books(self, db, at):
        from email.utils import format_datetime
        from app.comparison.native_observation import PMUS_STREAM
        from app.storage.current_rows import contract_id

        self.ingest(db, page())
        _, original = native_book(db, at)
        fee_mode.set_enabled(db, True)
        books = {}
        for venue, market, streamed in (('polymarket_us', 'http', False), ('kalshi', 'http', False),
                                         ('polymarket_us', 'stream', True)):
            book = deepcopy(original)
            quote = book['_record']
            event = quote['event']
            event.update(provider=venue, id=f'{venue}-event')
            market_id = f'{venue}-{market}'
            quote['quote'].update(venue=venue)
            quote['quote']['source'].update(provider=venue, native_event_id=event['id'], native_market_id=market_id)
            receipt = (dict(source=PMUS_STREAM, market_slug=market_id) if streamed else
                       dict(status=200, path=f'/markets/{market_id}/book', date=format_datetime(at, usegmt=True)))
            expiry = (at - timedelta(seconds=1)).isoformat()
            book.update(venue=venue, market_id=market_id, event_id=event['id'], payout_usd='1',
                        valid_until=expiry, receipts=[dict(receipt, received_at=at.isoformat())],
                        levels=[dict(price='0.48', quantity='750')], price_bands=[['.01', '.99', '.01']],
                        fee=dict(model='kalshi_direct_taker_order' if venue == 'kalshi'
                                 else 'polymarket_us_standard_taker_bound',
                                 coefficient='.07' if venue == 'kalshi' else '.11',
                                 schedule_revision='reviewed-fixture'),
                        quantity_increment='0.01')
            book['contract'].update(expected(quote))
            books[contract_id(quote)] = book

        def reference(when):
            return (dict(probability='0.512', fair_odds='-105', book='pinnacle',
                         prices=[dict(source_at=when.isoformat(), received_at=when.isoformat())]),
                    when + timedelta(minutes=30), None)

        with patch('app.storage.native_trading.reference', return_value=reference(at)):
            self.assertEqual(native_trading.publish(db, books, at=at)['published'], 3)
        return books, reference

    async def test_new_reference_recalculates_http_and_stream_observations(self):
        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            books, reference = self._publish_http_and_stream_books(db, at)
            checked = at + timedelta(minutes=1)
            with patch('app.storage.native_trading.reference', return_value=reference(checked)):
                self.assertEqual(native_trading.publish(db, books, at=checked, reference_only=True)['published'], 3)

            packet = native_trading.dashboard(db, at=checked, until=checked + native_trading.HORIZON,
                                              view='upcoming', live_projection=True)
            quotes = {q['native_source']['native_market_id']: q
                      for row in packet['rows'] for q in (row, *row['other_quotes'])}
            self.assertEqual({q['native_source']['native_market_id'] for q in packet['positive_offers']},
                             {'polymarket_us-http', 'kalshi-http', 'polymarket_us-stream'})
            for market_id in ('polymarket_us-http', 'kalshi-http'):
                quote = quotes[market_id]
                self.assertEqual(stamp(quote['reference_checked_at']), checked)
                self.assertEqual(quote['display']['posted_odds'], '+108')
                self.assertEqual(quote['calculation']['status'], 'positive')
                query = dict(offer_id=quote['id'], market_id=quote['market_id'], pull_id=quote['pull_id'],
                             revision=quote['revision'], amount='25')
                detail = native_trading.detail(db, query, at=checked, stake='25')
                self.assertEqual(detail['preview_offer']['display']['posted_odds'], '+108')
                self.assertEqual(detail['liquidity']['size_status'], 'full_size')

            gap_at = checked + timedelta(seconds=1)
            depth = dict(feed_activity={'polymarket_us': {'last_stream_gap_at': gap_at.isoformat(),
                'last_stream_response_at': (gap_at + timedelta(seconds=1)).isoformat()}})
            status = dict(background_work=dict(progress=dict(dashboard_depth=depth)))
            db.execute("""INSERT INTO data_runtime
                (runtime_id,owner_pid,started_at,heartbeat_at,state,config,source_status,dispatch,
                 status,fingerprint,paused_sources,global_stopped)
                VALUES ('depth-gap',1,%s,%s,'running','{}','{}',true,%s,'fixture','[]',false)""",
                (at, at, Jsonb({})))
            stale = native_trading.dashboard(db, at=checked, until=checked + native_trading.HORIZON,
                                             view='upcoming', live_projection=True)
            # A stalled runtime leaves the prior observation readable but
            # cannot assert that the sportsbook reference is still live.
            self.assertFalse(stale['positive_offers'])
            stale_stream = next(quote for row in stale['rows'] for quote in (row, *row['other_quotes'])
                                if quote['native_source']['native_market_id'] == 'polymarket_us-stream')
            self.assertEqual(stale_stream['calculation']['status'], 'unavailable')
            self.assertEqual(stale_stream['last_calculation']['revision'], stale_stream['revision'])
            self.assertFalse(stale_stream['liquidity']['qualifies'])
            query = {key: stale_stream[key] for key in ('market_id', 'pull_id', 'revision')}
            stale_preview = native_trading.detail(db, dict(query, offer_id=stale_stream['id'], amount='25'),
                                                 at=checked, stake='25')
            self.assertEqual(stale_preview['liquidity']['size_status'], 'full_size')
            db.execute("UPDATE data_runtime SET heartbeat_at=%s,status=%s WHERE singleton", (gap_at, Jsonb(status)))
            after_gap = gap_at + timedelta(seconds=2)
            packet = native_trading.dashboard(db, at=after_gap, until=after_gap + native_trading.HORIZON,
                                              view='upcoming', live_projection=True)
            self.assertEqual(len(packet['positive_offers']), 3)
            stream_before = quotes['polymarket_us-stream']
            current_quotes = {q['native_source']['native_market_id']: q
                              for row in packet['rows'] for q in (row, *row['other_quotes'])}
            stream_after = current_quotes['polymarket_us-stream']
            self.assertEqual(stream_after['display']['posted_odds'], stream_before['display']['posted_odds'])
            self.assertEqual(stream_after['revision'], stream_before['revision'])
            query = {key: stream_after[key] for key in ('market_id', 'pull_id', 'revision')}
            detail = native_trading.detail(db, dict(query, offer_id=stream_after['id']), at=after_gap, stake='25')
            self.assertEqual(detail['liquidity']['size_status'], 'full_size')

    async def test_http_book_must_reconfirm_after_its_own_acknowledged_source_pause(self):
        from email.utils import format_datetime
        from app.collection.runtime_status import RuntimeState

        at = stamp(AT)
        checked = at + timedelta(minutes=1)
        with self.connect() as db, db.transaction(force_rollback=True):
            books, reference = self._publish_http_and_stream_books(db, at)

            def pause(identity, venue, when, state='acknowledged'):
                db.execute("""INSERT INTO data_runtime_command
                    (id,runtime_id,action,body,created_at,started_at,expires_at,state)
                    VALUES (%s,'prior-runtime','pause',%s,%s,%s,%s,%s)""",
                    (identity, Jsonb(dict(source=venue)), when - timedelta(seconds=1), when, checked, state))

            def board(when):
                packet = native_trading.dashboard(db, at=when, until=when + native_trading.HORIZON,
                                                  view='upcoming', worktable=True, live_projection=True)
                return {item['native_source']['native_market_id']: item
                        for group in packet['rows'] for item in (group, *group['other_quotes'])}

            pause('older', 'kalshi', at - timedelta(seconds=1))
            pause('kalshi-boundary', 'kalshi', at)
            pause('failed', 'polymarket_us', at, 'failed')
            pause('pending', 'polymarket_us', at, 'pending')
            # Repricing republishes the stale quote without a new exchange check.
            with patch('app.storage.native_trading.reference', return_value=reference(checked)):
                self.assertEqual(native_trading.publish(db, books, at=checked, reference_only=True)['published'], 3)
            rows = board(checked)
            self.assertEqual(rows['polymarket_us-http']['calculation']['status'], 'positive')
            stale = rows['kalshi-http']
            self.assertEqual(stale['book_status'], 'needs_recheck')
            self.assertEqual(stale['calculation']['status'], 'unavailable')
            query = dict(offer_id=stale['id'], market_id=stale['market_id'], pull_id=stale['pull_id'],
                         revision=stale['revision'])
            for fields in ({}, {'amount': '25'}):
                detail = native_trading.detail(db, dict(query, **fields), at=checked, stake='25')
                self.assertEqual(detail['liquidity']['reason'], 'native_book_gap')
            (coverage,) = native_trading_dashboard.coverage(db, at=checked, venue='kalshi')['coverage']
            self.assertEqual(coverage['reasons']['native_book_gap'], 1)
            counts = native_trading.dashboard_books(db, at=checked, sport=None, family=None, focused=False, timings={})
            self.assertEqual(next(row['confirmed_priced_markets'] for row in counts['confirmed_venue_books']['venues']
                                  if row['venue'] == 'kalshi'), 0)

            pause('pmus-boundary', 'polymarket_us', at + timedelta(seconds=1))
            db.execute("""INSERT INTO data_runtime_command (id,runtime_id,action,body,created_at,expires_at,state)
                SELECT 'resume-'||n,'prior-runtime','resume','{"source":"kalshi"}',%s,%s,'acknowledged'
                FROM generate_series(1,65) n""", (checked, checked))
            RuntimeState().pending(db)
            kept = db.execute("SELECT id FROM data_runtime_command WHERE state<>'pending'").fetchall()
            self.assertEqual(len(kept), 64)
            self.assertEqual({row['id'] for row in kept if not row['id'].startswith('resume-')},
                             {'kalshi-boundary', 'pmus-boundary'})
            packet = native_trading.dashboard(db, at=checked, until=checked + native_trading.HORIZON,
                                              view='upcoming', live_projection=True)
            self.assertEqual([row['native_source']['native_market_id'] for row in packet['positive_offers']],
                             ['polymarket_us-stream'])

            renewed = checked + timedelta(seconds=1)
            book = next(book for book in books.values() if book['venue'] == 'kalshi')
            book.update(received_at=renewed.isoformat(), valid_until=(renewed + timedelta(seconds=20)).isoformat())
            book['receipts'][0].update(received_at=renewed.isoformat(), date=format_datetime(renewed, usegmt=True))
            with patch('app.storage.native_trading.reference', return_value=reference(renewed)):
                native_trading.publish(db, {'kalshi': book}, at=renewed)
            rows = board(renewed)
            self.assertEqual(rows['kalshi-http']['calculation']['status'], 'positive')
            self.assertEqual(rows['polymarket_us-http']['book_status'], 'needs_recheck')
            self.assertEqual(rows['polymarket_us-stream']['calculation']['status'], 'positive')

    async def test_novig_interruption_fences_rank_details_and_paper_until_each_book_confirms(self):
        from app.collection.runtime_status import NOVIG_INTERRUPTED_THROUGH, RuntimeState
        from app.dashboard.data_flow_audit import Scope, _OFFERS, _book_replay, _section
        from app.dashboard.data_upcoming import _venue_line
        from app.storage.native_trading_paper import current_paper_revision, paper_offers
        from app.storage.current_rows import contract_id

        at = stamp(AT)
        checked = at + timedelta(minutes=1)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            _, original = native_book(db, at)
            fee_mode.set_enabled(db, True)
            books = {}
            for venue, market, price in (('novig', 'buffalo', '0.28'), ('novig', 'nashville', '0.455'),
                                         ('kalshi', 'peer', '0.49')):
                book = deepcopy(original)
                quote = book['_record']
                event = quote['event']
                event.update(provider=venue, id=f'{venue}-event')
                quote['quote'].update(venue=venue)
                quote['quote']['source'].update(provider=venue, native_event_id=event['id'], native_market_id=market)
                book.update(venue=venue, market_id=market, event_id=event['id'], catalog_only=False,
                            payout_usd='1' if venue == 'kalshi' else '0.01',
                            levels=[dict(price=price, quantity='20000')], price_bands=[['.01', '.99', '.01']],
                            quantity_increment='0.01' if venue == 'kalshi' else '1')
                if venue == 'kalshi':
                    book['fee'] = dict(model='kalshi_direct_taker_order', coefficient='.07',
                                       schedule_revision='reviewed-fixture')
                book['contract'].update(expected(quote))
                books[contract_id(quote)] = book

            def reference(fair):
                return (dict(probability=fair, fair_odds='-109', book='pinnacle', prices=[{
                    'source_at': at.isoformat(), 'received_at': at.isoformat(),
                }]), checked + timedelta(hours=1), None)

            def board(when, venue=None):
                packet = native_trading.dashboard(db, at=when, until=when + native_trading.HORIZON,
                                                  view='upcoming', live_projection=True, worktable=True, venue=venue)
                return {item['native_source']['native_market_id']: item
                        for group in packet['rows'] for item in (group, *group['other_quotes'])}

            with patch('app.storage.native_trading.reference', return_value=reference('0.52')):
                self.assertEqual(native_trading.publish(db, books, at=at)['published'], 3)
            before = board(at)
            self.assertEqual({key: row['calculation']['reason'] for key, row in before.items()
                              if row['calculation']['status'] != 'positive'}, {})
            runtime = RuntimeState()
            runtime.started_at = at
            status = dict(worker_health=dict(feeds=[dict(provider='novig', owner='dashboard_collector',
                state='stalled', last_accepted_at=at.isoformat())]))
            authority = dict(runtime_id='fixture', state='running', status=status,
                config={}, states={}, dispatch=True, fingerprint='fixture', paused_sources=[], global_stopped=False)
            runtime._write_authority(db, authority)
            runtime._write_authority(db, dict(authority, runtime_id='restarted', status={}))
            self.assertEqual(stamp(db.execute('SELECT status->>%s cutoff FROM data_runtime',
                                            (NOVIG_INTERRUPTED_THROUGH,)).fetchone()['cutoff']), at)

            with patch('app.storage.native_trading.reference', return_value=reference('0.54')):
                native_trading.publish(db, books, at=checked, reference_only=True)
                with patch.object(native_trading_dashboard, 'DASHBOARD_WORKTABLE_HEAD_BATCH', 1):
                    after = board(checked)
                self.assertEqual(after, board(checked, 'kalshi') | board(checked, 'novig'))
                self.assertEqual(after['peer']['calculation']['status'], 'positive')
                for market in ('buffalo', 'nashville'):
                    row = after[market]
                    self.assertEqual(row['book_status'], 'needs_recheck')
                    self.assertEqual(row['calculation']['status'], 'unavailable')
                    self.assertEqual(row['saved_price']['observed_quantity'], '20000')
                    self.assertEqual(row['saved_price']['odds'], before[market]['saved_price']['odds'])
                    self.assertEqual(stamp(row['times']['received_at']), at)
                    self.assertEqual(stamp(row['last_calculation']['calculated_at']), checked)
                    query = dict(offer_id=row['id'], market_id=row['market_id'], pull_id=row['pull_id'], revision=row['revision'])
                    preview = native_trading.detail(db, dict(query, amount='25'), at=checked, stake='25')
                    self.assertEqual(preview['liquidity']['reason'], 'native_book_gap')
                    (exact,) = native_trading_dashboard.current_offers(db, at=checked, ids=[row['id']], exact=True, observed=True)
                    self.assertFalse(exact['executable'])
                    game = (exact['event_id'], exact['starts_at'])
                    self.assertFalse(native_trading_dashboard.current_offers(db, at=checked, games=[game],
                        ids=[row['id']], priced_only=True, observed=True))
                    (dated,) = native_trading_dashboard.current_offers(db, at=checked, games=[game],
                        ids=[row['id']], priced_only=True, observed=True, include_recheck=True)
                    saved = _venue_line(dated)
                    self.assertTrue(saved['last_observed'])
                    self.assertIsNone(saved['ev'])
                    self.assertIsNotNone(saved['recorded_ev'])
                    self.assertIsNotNone(saved['observed_purchase_usd'])
                    self.assertFalse(current_paper_revision(db, game=game,
                        offer=dict(offer_id=row['id'], snapshot_id=row['revision']), at=checked))
                    self.assertFalse(any(item['offer_id'] == row['id'] for item in paper_offers(
                        db, game=game, at=checked, minimum_ev=0, observed=True).candidates))

                cid, book = next((cid, book) for cid, book in books.items() if book['market_id'] == 'buffalo')
                recovered_at = checked + timedelta(seconds=1)
                fresh = dict(book, received_at=recovered_at.isoformat(), source_at=recovered_at.isoformat(),
                             valid_until=(recovered_at + timedelta(seconds=5)).isoformat(), sequence=11)
                native_trading.publish(db, {cid: fresh}, at=recovered_at)
                recovered = board(recovered_at)
                self.assertEqual(recovered['buffalo']['calculation']['status'], 'positive')
                self.assertEqual(recovered['nashville']['book_status'], 'needs_recheck')

                sample = _section(db, _OFFERS, Scope(checked, recovered_at + timedelta(seconds=1),
                                                      source='novig', offer=recovered['buffalo']['id'], limit=1))
                (evidence,) = sample['rows']
                self.assertEqual(evidence['revision'], recovered['buffalo']['revision'])
                self.assertEqual(_book_replay(db, evidence['revision'], evidence)['state'], 'matches')

                empty_at = recovered_at + timedelta(seconds=1)
                empty = dict(fresh, levels=[], complete=True, received_at=empty_at.isoformat(),
                             source_at=empty_at.isoformat(), sequence=12)
                native_trading.publish(db, {cid: empty}, at=empty_at)
                self.assertEqual(board(empty_at)['buffalo']['calculation']['status'], 'unavailable')

    async def test_newer_novig_catalog_replaces_price_and_size_by_receipt_order(self):
        from email.utils import format_datetime

        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            _, book = native_book(db, at)
            fee_mode.set_enabled(db, False)
            book.update(catalog_only=False, sequence=1188, source_at=None,
                        levels=[dict(price='0.405', quantity='20000')],
                        receipts=[dict(status=200, date=format_datetime(at, usegmt=True),
                            received_at=at.isoformat(), sequence=1188,
                            path=f"/v3/public/catalog/markets/{book['market_id']}/book")])
            deadline = stamp(book['valid_until'])
            checked = deadline + timedelta(seconds=1)

            def catalog(price, received=checked, *, source=None, size='50000'):
                return dict(book, catalog_only=True, sequence=None, levels=[dict(price=price, quantity=size)],
                            received_at=received.isoformat(), valid_until=(received + timedelta(seconds=10)).isoformat(),
                            receipts=[dict(status=200, date=format_datetime(source or received, usegmt=True),
                                received_at=received.isoformat(), path='/v3/public/catalog/markets')])

            def dashboard(clock, **kwargs):
                return native_trading.dashboard(db, at=clock, until=clock + native_trading.HORIZON,
                                                view='upcoming', live_projection=True, **kwargs)

            with patch('app.storage.native_trading.reference', return_value=(
                    dict(probability='0.446', fair_odds='+124', book='pinnacle'), checked + timedelta(minutes=1), None)):
                self.assertEqual(native_trading.publish(db, {'under': book}, at=at)['published'], 1)
                (first,) = dashboard(at)['rows']
                query = dict(offer_id=first['id'], market_id=first['market_id'], pull_id=first['pull_id'],
                             revision=first['revision'], amount='25')
                before = native_trading.detail(db, query, at=at, stake='25')
                self.assertEqual(before['liquidity']['status'], 'full_size')
                self.assertEqual(stamp(before['preview_offer']['eligible_until']), stamp(book['contract']['starts_at']))
                aged = dashboard(checked, pins=[first['id']])
                (old,) = aged['tracked_offers']
                self.assertEqual(old['revision'], first['revision'])
                self.assertEqual(old['calculation'], first['calculation'])
                elapsed = native_trading.detail(db, query, at=checked, stake='25')
                self.assertEqual(elapsed['liquidity']['size_status'], 'full_size')
                self.assertEqual(elapsed['preview_offer']['display']['posted_odds'], '+147')
                self.assertEqual(native_trading.publish(db, {'under': catalog('0.46', source=at)}, at=checked)['published'], 0)

                same_price = catalog('81/200', deadline - timedelta(seconds=1), size='15000')
                self.assertEqual(native_trading.publish(db, {'under': same_price}, at=checked)['published'], 1)
                (refreshed,) = dashboard(checked)['rows']
                self.assertEqual(refreshed['display']['posted_odds'], '+147')
                self.assertEqual(refreshed['saved_price']['observed_quantity'], '15000')
                refreshed_query = dict(offer_id=refreshed['id'], market_id=refreshed['market_id'],
                                       pull_id=refreshed['pull_id'], revision=refreshed['revision'])
                saved = native_trading.detail(db, refreshed_query, at=checked, frozen=True)['native_offer']['book']
                self.assertTrue(saved['catalog_only'])
                self.assertEqual(saved['levels'], same_price['levels'])

                direct_at = checked + timedelta(seconds=1)
                newer_direct = dict(book, sequence=1189, received_at=direct_at.isoformat(),
                                    valid_until=(direct_at + timedelta(seconds=5)).isoformat(),
                                    receipts=[dict(book['receipts'][0], sequence=1189,
                                        date=format_datetime(direct_at, usegmt=True), received_at=direct_at.isoformat())])
                self.assertEqual(native_trading.publish(db, {'under': newer_direct}, at=direct_at)['published'], 1)
                changed_at = checked + timedelta(seconds=2)
                self.assertEqual(native_trading.publish(db, {'under': catalog('0.46', changed_at)}, at=changed_at)['published'], 1)
                (changed,) = dashboard(changed_at)['rows']
                self.assertEqual(changed['display']['posted_odds'], '+117')
                self.assertEqual(changed['calculation']['status'], 'negative')
                self.assertNotEqual(changed['revision'], first['revision'])
                frozen = native_trading.detail(db, query, at=checked, frozen=True)
                self.assertEqual(frozen['native_offer']['book']['sequence'], 1188)
                self.assertEqual(frozen['native_offer']['row']['display']['posted_odds'], '+147')

    async def test_exact_reference_recheck_and_material_change_reach_details(self):
        from dataclasses import replace
        import json

        from app.collection.sportsgameodds_adapter import parse_page
        from app.storage.sportsgameodds_reference import prepare_page, upsert_rows

        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            _, book = native_book(db, at)
            # The experiment here is sportsbook delivery, with valid native depth throughout.
            book['valid_until'] = book['contract']['starts_at']
            native_trading.publish(db, {"book": book}, at=at)

            def dashboard(when, *, focused=False, pins=()):
                return native_trading.dashboard(db, at=when, until=when + native_trading.HORIZON,
                    view="ranked", live_projection=True, focused=focused, pins=pins)

            def admit(data, when, pull):
                parsed = parse_page(json.dumps(data).encode(), when.isoformat())
                acquired = replace(parsed, pull_id=pull, attempt_id=pull + "-attempt", request_scope={})
                upsert_rows(db, prepare_page(acquired))

            (first,) = dashboard(at)["positive_offers"]
            query = dict(offer_id=first["id"], market_id=first["market_id"],
                         pull_id=first["pull_id"], revision=first["revision"])
            original = native_trading.detail(db, query, at=at, frozen=True)
            exact = native_trading.quote_instrument(original["native_offer"])
            late = at + timedelta(minutes=15, seconds=.6)
            (in_flight,) = dashboard(late, focused=True)["positive_offers"]
            self.assertEqual(in_flight["revision"], first["revision"])

            checked = at + timedelta(minutes=16)
            admit(page(), checked, "second-poll")
            confirmation = dashboard(checked, pins=[first["id"]])
            (same_price,) = confirmation["tracked_offers"]
            self.assertEqual(same_price["id"], first["id"])
            self.assertEqual(same_price["display"]["net_ev"], first["display"]["net_ev"])
            self.assertEqual(stamp(same_price["reference_checked_at"]), checked)
            self.assertEqual(stamp(confirmation["positive_offers"][0]["reference_checked_at"]), checked)
            self.assertEqual(same_price["reference_as_of"], original["native_offer"]["row"]["reference_as_of"])
            updated = native_trading.detail(db, dict(query, amount="100"), at=checked, quote_identity=exact)
            self.assertEqual(updated["preview_offer"]["revision"], same_price["revision"])
            self.assertEqual(stamp(updated["preview_offer"]["reference_checked_at"]), checked)
            self.assertEqual(native_trading.detail(db, query, at=checked, frozen=True), original)

            changed_at = checked + timedelta(minutes=1)
            changed_page = page()
            offer = changed_page["data"][0]["odds"]["points-home-game-sp-home"]["byBookmaker"]["fanduel"]
            offer.update(odds="+120", lastUpdatedAt=changed_at.isoformat())
            admit(changed_page, changed_at, "changed-poll")
            (changed,) = dashboard(changed_at)["positive_offers"]
            self.assertNotEqual(changed["display"]["net_ev"], first["display"]["net_ev"])
            # This fixture's original, non-Production book is minutes old.
            # The reprice belongs in the narrow delivery lane without
            # extending the original book receipt or conferring authority.
            def narrow(when):
                return native_trading.dashboard(db, at=when, until=when + native_trading.HORIZON,
                    venue="novig", view="upcoming", worktable=True, include_schedule=False, recent_novig=True)

            (replayed,) = narrow(changed_at)["rows"]
            self.assertEqual(replayed["revision"], changed["revision"])
            self.assertEqual(stamp(replayed["times"]["received_at"]), at)
            self.assertEqual(replayed["book_sequence"], book["sequence"])
            self.assertTrue(replayed["reference_keys"])
            self.assertFalse(replayed["quote_authority"]["eligible"])

            withdrawn_at = changed_at + timedelta(minutes=1)
            offer["available"] = False
            admit(changed_page, withdrawn_at, "withdrawn-poll")
            self.assertEqual(dashboard(withdrawn_at, focused=True)["positive_offers"], [])
            self.assertEqual(dashboard(withdrawn_at)["positive_offers"], [])
            (withdrawn,) = narrow(withdrawn_at)["rows"]
            self.assertNotEqual(withdrawn["revision"], replayed["revision"])
            self.assertIsNone(withdrawn["display"]["net_ev"])
            self.assertEqual(withdrawn["saved_price"]["observed_quantity"], replayed["saved_price"]["observed_quantity"])

    async def test_fresh_book_count_survives_confirmed_unchanged_http_book(self):
        from email.utils import format_datetime

        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            _, book = native_book(db, at)

            def observation(origin, received):
                return dict(book, source_at=None, received_at=received.isoformat(),
                            valid_until=(origin + timedelta(seconds=5)).isoformat(),
                            receipts=[dict(status=200, received_at=received.isoformat(),
                                path=f"/v3/public/catalog/markets/{book['market_id']}/book",
                                sequence=book["sequence"],
                                headers={"date": format_datetime(origin, usegmt=True),
                                         "age": str(int((received-origin).total_seconds()))})])

            first = observation(at, at)
            native_trading.publish(db, {"one": first}, at=at)
            evidence_query = """SELECT s.payload->'book_evidence' evidence FROM native_trading_offer o
                              JOIN native_trading_snapshot s ON s.id=o.snapshot_id"""
            original = db.execute(evidence_query).fetchone()["evidence"]
            later = at + timedelta(seconds=3)
            cached = observation(at, later)
            discarded = native_trading.publish(db, {"one": cached}, at=later)
            self.assertEqual((discarded["published"], discarded['feed_publications']), (0, {}))
            renewed = observation(later, later)
            admitted = native_trading.publish(db, {"one": renewed}, at=later)
            self.assertEqual(admitted["published"], 1)
            self.assertEqual(admitted['feed_publications']['novig'],
                             dict(last_accepted_at=later.isoformat(), last_unchanged_price_at=later.isoformat(),
                                  last_publication_at=later.isoformat()))
            kickoff = stamp(book["contract"]["starts_at"])
            self.assertEqual(list(admitted["priced_expiries"].values()), [stamp(renewed["valid_until"])])
            current = db.execute(evidence_query).fetchone()["evidence"]
            self.assertEqual(current["state_revision"], original["state_revision"])
            self.assertNotEqual(current["witness_sha256"], original["witness_sha256"])
            self.assertEqual(current["confirmed_at"], later.isoformat())
            self.assertEqual(current["admitted_at"], later.isoformat())

            deadline = stamp(first["valid_until"])
            (novig,) = [venue for venue in native_trading.fresh_books(
                db, at=deadline, until=deadline + native_trading.HORIZON,
            ) if venue["venue"] == "novig"]
            (bucket,) = novig["expiries"]
            self.assertEqual((stamp(bucket["at"]), bucket["count"]), (kickoff, 1))
            self.assertEqual(stamp(novig["last_priced_book_received_at"]), later)
            expired = kickoff
            self.assertFalse(any(venue["expiries"] for venue in native_trading.fresh_books(
                db, at=expired, until=expired + native_trading.HORIZON,
            )))

    async def test_confirmed_book_count_deduplicates_sides_and_honors_kickoff(self):
        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            source, home = native_book(db, at)
            market = home["market_id"]
            away_contract = record("novig", home["_record"]["event"], market, "away-outcome",
                                   "buy", "spread", "away", "1.5", settlement={}, main=True)
            away = dict(home, outcome_id="away-outcome", _record=away_contract,
                        contract={**home["contract"], **expected(away_contract)},
                        valid_until=(at + timedelta(seconds=3)).isoformat())
            self.assertEqual(native_trading.publish(db, {"home": home, "away": away}, at=at)["published"], 2)
            renewed_at = at + timedelta(seconds=2)
            home = dict(home, sequence=11, source_at=renewed_at.isoformat(), received_at=renewed_at.isoformat(),
                        valid_until=(renewed_at + timedelta(seconds=5)).isoformat())
            self.assertEqual(native_trading.publish(db, {"home": home}, at=renewed_at)["published"], 1)
            self.assertEqual(db.execute("SELECT count(*) n FROM native_trading_snapshot").fetchone()["n"], 3)

            def count(when, **filter_changes):
                scope = {"sport": source["competition"], "family": "spread", **filter_changes}
                packet = native_trading.dashboard_books(db, at=when, focused=False, timings={}, **scope)
                (compact,) = [row for row in packet["confirmed_venue_books"]["venues"] if row["venue"] == "novig"]
                (full,) = [row for row in packet["venue_books"] if row["venue"] == "novig"]
                self.assertEqual(compact["confirmed_priced_markets"], sum(bucket["count"] for bucket in full["expiries"]))
                latest = full["last_priced_book_received_at"]
                self.assertEqual(stamp(latest) if latest else None, renewed_at if compact["confirmed_priced_markets"] else None)
                return compact, full["known_markets"]

            sql_deadline = db.execute("SELECT %s::timestamptz deadline", (source["scheduled_start"],)).fetchone()["deadline"]
            expected_market = dict(venue="novig", confirmed_priced_markets=1, next_expiry_at=sql_deadline.isoformat())
            self.assertEqual(count(renewed_at), (expected_market, 1))
            self.assertEqual(count(stamp(away["valid_until"])), (expected_market, 1))
            zero = dict(venue="novig", confirmed_priced_markets=0, next_expiry_at=None)
            self.assertEqual(count(stamp(home["valid_until"])), (expected_market, 1))
            self.assertEqual(count(renewed_at, family="total"), (zero, 0))
            self.assertEqual(count(stamp(source["scheduled_start"])), (zero, 0))
            db.execute("UPDATE native_trading_offer SET published_at=%s", (renewed_at + timedelta(seconds=1),))
            self.assertEqual(count(renewed_at), (zero, 0))
            db.execute("UPDATE native_trading_offer SET published_at=%s", (renewed_at,))

            # A positive-size level and a price on different levels do not
            # constitute one priced side. Legacy malformed levels cannot count.
            db.execute("UPDATE native_trading_offer SET book=jsonb_set(book,'{levels}',%s)",
                       (Jsonb([dict(price="1", quantity="100"), dict(price=".5", quantity="0"), {}]),))
            self.assertEqual(count(renewed_at), (zero, 1))
            db.execute("UPDATE native_trading_offer SET book=jsonb_set(book,'{levels}',%s)",
                       (Jsonb([{}, dict(price="5/12", quantity="1")]),))
            self.assertEqual(count(renewed_at), (expected_market, 1))

            # A legacy number outside the projection's wire formats keeps the
            # exact Fraction predicate and the original ladder as its evidence.
            db.execute("UPDATE native_trading_offer SET book=jsonb_set(book,'{levels}',%s)",
                       (Jsonb([dict(price="5e-1", quantity="2/3")]),))
            self.assertTrue(db.execute("SELECT bool_and(priced IS NULL) AS preserved "
                                       "FROM native_trading_book_summary").fetchone()["preserved"])
            self.assertEqual(count(renewed_at), (expected_market, 1))
            db.execute("DELETE FROM native_trading_offer")
            self.assertEqual(db.execute("SELECT count(*) AS n FROM native_trading_book_summary").fetchone()["n"], 0)

    async def test_schedule_uses_newest_admitted_offer_for_an_unlinked_event(self):
        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            _, home = native_book(db, at)
            event = home["_record"]["event"]
            market = home["market_id"]
            away_record = record("novig", event, market, "away-outcome", "buy",
                                 "spread", "away", "1.5", settlement={}, main=True)
            away = dict(home, outcome_id="away-outcome", _record=away_record,
                        contract={**home["contract"], **expected(away_record)})
            self.assertEqual(native_trading.publish(db, {"home": home, "away": away}, at=at)["published"], 2)
            # Exercise the native-only schedule branch with one older sibling.
            db.execute("UPDATE native_trading_offer SET game_link=game_link - 'sgo_event_id'")
            newer = db.execute("SELECT id FROM native_trading_offer ORDER BY id DESC LIMIT 1").fetchone()["id"]
            later = at + timedelta(seconds=1)
            matchup = dict(home=event["home"], away=event["away"], title="Full Away Name at Home")
            db.execute("""
                UPDATE native_trading_offer SET published_at=%s,
                    record=jsonb_set(record,'{event,native_role_evidence,schedule_matchup}',%s)
                WHERE id=%s
                """, (later, Jsonb(matchup), newer))
            (game,) = native_trading_dashboard.current_games(
                db, at=later, until=later + native_trading.HORIZON, event="novig:" + event["id"])
            self.assertEqual(game["schedule_title"], matchup["title"])

    async def test_upcoming_retains_exact_dated_negative_values_beyond_snapshot_rotation(self):
        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            schedule, book = native_book(db, at)
            book["levels"] = [dict(price=".7", quantity="200000")]
            self.assertEqual(native_trading.publish(db, {"one": book}, at=at)["published"], 1)

            def upcoming(now):
                return native_trading.dashboard(db, at=now, until=now + native_trading.HORIZON,
                                               view="upcoming", live_projection=True)

            original = upcoming(at)
            (live,) = original["rows"]
            self.assertEqual(live["calculation"]["status"], "negative")
            self.assertEqual(original["schedule_only"], [])
            self.assertEqual(original["scheduled_games"][0]["event_id"], schedule["id"])
            self.assertEqual(stamp(live["saved_price"]["as_of"]), stamp(book["source_at"]))
            self.assertEqual(live["saved_price"]["observed_quantity"], "200000")
            self.assertTrue(live["saved_reference"]["as_of"])
            self.assertTrue(live["saved_reference"]["evidence_available"])

            at_gap = at + native_trading.DASHBOARD_LAST_SEEN + timedelta(minutes=1)
            (aged,) = upcoming(at_gap)["rows"]
            self.assertEqual(aged["calculation"], live["calculation"])
            self.assertGreater(stamp(aged["saved_reference"]["valid_until"]), at_gap)
            self.assertEqual(aged["book_status"], "fresh")
            self.assertEqual(aged["dashboard_depth"], live["dashboard_depth"])
            self.assertNotIn("eligibility_reason", aged)
            self.assertEqual(aged["saved_price"]["observed_quantity"], "200000")

            withdrawn_at = at_gap + timedelta(seconds=1)
            withdrawn = dict(book, sequence=11, received_at=withdrawn_at.isoformat(),
                             source_at=withdrawn_at.isoformat(), levels=[], reason="native_market_withdrawn")
            with patch.object(native_trading, "reference", return_value=(None, None, "reference_stale")):
                self.assertEqual(native_trading.publish(db, {"one": withdrawn}, at=withdrawn_at)["published"], 1)
                self.assertEqual(native_trading.publish(db, {"one": withdrawn}, at=withdrawn_at)["published"], 0)
            after_prune = withdrawn_at + native_trading.DASHBOARD_EVIDENCE_AGE + timedelta(seconds=1)
            native_trading.publish(db, {}, at=after_prune, prune=True)
            self.assertFalse(db.execute("SELECT 1 FROM native_trading_snapshot WHERE id=%s", (live["revision"],)).fetchone())

            (saved,) = upcoming(after_prune)["rows"]
            self.assertEqual(saved["id"], live["id"])
            self.assertNotEqual(saved["revision"], live["revision"])
            self.assertEqual(saved["book_status"], "withdrawn")
            self.assertIsNone(saved["display"]["posted_odds"])
            self.assertIsNone(saved["display"]["fair_odds"])
            self.assertIsNone(saved["calculation"]["net_ev_percent"])
            self.assertNotIn("dashboard_depth", saved)
            for field in ("saved_price", "saved_reference", "last_calculation"):
                value = saved[field]
                self.assertEqual(value["revision"], live["revision"])
                self.assertFalse(value["evidence_available"])
            self.assertEqual(saved["saved_price"]["as_of"], live["saved_price"]["as_of"])
            self.assertEqual(saved["saved_price"]["fee_basis"], live["saved_price"]["fee_basis"])
            self.assertEqual(saved["saved_price"]["fee_basis"]["modeled_fee_usd"], "0")
            self.assertEqual(saved["saved_price"]["observed_quantity"], "200000")
            self.assertEqual(saved["saved_reference"]["as_of"], live["saved_reference"]["as_of"])
            self.assertIsNone(saved["saved_reference"]["valid_until"])
            self.assertEqual(saved["last_calculation"]["net_ev_percent"], live["calculation"]["net_ev_percent"])
            self.assertEqual(stamp(saved["last_calculation"]["calculated_at"]), at)

    async def test_upcoming_leaves_only_on_game_lifecycle_and_keeps_history(self):
        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            schedule, book = native_book(db, at)
            # The first receipt can arrive after its HTTP cache window.
            expired_book = dict(book, valid_until=(at - timedelta(seconds=1)).isoformat())
            self.assertEqual(native_trading.publish(db, {"first": expired_book}, at=at)["published"], 1)

            def board(now):
                return native_trading.dashboard(db, at=now, until=now + native_trading.HORIZON,
                                                view="upcoming")

            (first,) = board(at)["rows"]
            self.assertIsNotNone(first["calculation"]["net_ev_percent"])
            self.assertEqual(first["saved_price"]["observed_quantity"], book["levels"][0]["quantity"])
            later = at + timedelta(minutes=10)
            newer = dict(expired_book, sequence=book["sequence"] + 1, source_at=later.isoformat(),
                         received_at=later.isoformat(), levels=[dict(price=".30", quantity="300000")])
            self.assertEqual(native_trading.publish(db, {"new": newer}, at=later)["published"], 1)
            self.assertEqual(native_trading.publish(db, {"old": expired_book}, at=later)["published"], 0)
            (current,) = board(later)["rows"]
            self.assertNotEqual(current["revision"], first["revision"])
            self.assertNotEqual(current["calculation"], first["calculation"])
            self.assertEqual(current["saved_price"]["observed_quantity"], "300000")
            self.assertEqual(current["posted"]["native_price_probability"], "0.3")

            kickoff = stamp(schedule["scheduled_start"])
            self.assertEqual(board(kickoff)["rows"], [])
            self.assertEqual(board(kickoff)["scheduled_games"], [])
            for state in ("cancelled", "postponed"):
                with self.subTest(state=state), db.transaction(force_rollback=True):
                    source = page()
                    source["data"][0]["status"][state] = True
                    self.ingest(db, source)
                    removed = board(later)
                    self.assertEqual(removed["rows"], [])
                    self.assertEqual(removed["scheduled_games"], [])
                    key = {name: current[name] for name in ("market_id", "pull_id", "revision")}
                    saved = native_trading.detail(db, dict(key, offer_id=current["id"]), at=later, frozen=True)
                    self.assertEqual(saved["native_offer"]["row"]["revision"], current["revision"])

    async def test_posted_price_amount_follows_compatible_book_after_original_prunes(self):
        from email.utils import format_datetime

        at = datetime.now(timezone.utc)
        event = native_event(
            "novig", "amount-regression", "NCAAB", at + timedelta(hours=1),
            {"home": "NCAAB:DUKE", "away": "NCAAB:UNC"},
            {"home": "Duke", "away": "North Carolina"}, proof={"fixture": "exact schedule"},
        )
        selection = record(
            "novig", event, "amount-market", "amount-home", "buy", "spread", "home", "-10.5",
            settlement={}, main=True,
        )
        book = admitted((".25", 10000), (".30", 50000), coefficient=".03")
        received = at - timedelta(seconds=1)
        book.update(
            event_id=event["id"], market_id="amount-market", outcome_id="amount-home",
            opposite_outcome_id="amount-away", native_side="buy", _record=selection,
            source_at=None, received_at=received.isoformat(),
            receipts=[dict(status=200, received_at=received.isoformat(),
                           path="/v3/public/catalog/markets/amount-market/book", sequence=1,
                           date=format_datetime(received, usegmt=True))],
            valid_until=(at + timedelta(minutes=1)).isoformat(), sequence=1,
        )
        book["contract"].update(expected(selection))
        fair = dict(probability=".275", fair_odds="+264", book="pinnacle")

        def publish(observation, now, reference=fair):
            with self.connect() as db, patch(
                "app.storage.native_trading.reference",
                return_value=(reference, now + timedelta(minutes=1) if reference else None, None),
            ):
                self.assertEqual(native_trading.publish(db, {"one": observation}, at=now)["published"], 1)
                return db.execute("SELECT snapshot_id FROM public.native_trading_offer").fetchone()["snapshot_id"]

        with self.connect() as db:
            fee_mode.set_enabled(db, False)
        revision = publish(book, at)
        with self.connect() as db:
            (quote,) = native_trading.dashboard(db, at=at, until=at + timedelta(hours=2), view="all")["rows"]
        query = dict(offer_id=quote["id"], **{key: quote[key] for key in ("market_id", "pull_id", "revision")})
        self.assertEqual(query["revision"], revision)
        app = web.Application(middlewares=[dashboard_guard(MagicMock(database_mode=True), logger=MagicMock())])
        with patch("app.dashboard.research_api.CatalogReads", return_value=CatalogReads(self.connect)), \
                patch("app.dashboard.research_api.CATALOG_READ_CAPACITY", 1):
            mount(app)
        async with TestClient(TestServer(app)) as client:
            origin = str(client.make_url("/")).rstrip("/")
            path = "/api/research/dashboard-liquidity"

            async def check(amount, **changes):
                response = await client.post(path, json=dict(query, amount=amount, **changes), headers={"Origin": origin})
                self.assertEqual(response.status, 200, await response.text())
                packet = await response.json()
                self.assertEqual(packet["provider_requests"], 0)
                return packet

            export = await client.get("/api/research/market-export", params=query)
            frozen = await export.read()
            original_model = (await export.json())["native_offer"]["row"]["liquidity"]
            self.assertEqual(original_model["modeled_stake_usd"], "100")
            self.assertEqual(original_model["modeled_average_price"], "2/7")
            self.assertEqual(original_model["modeled_net_ev"], "-0.0375")
            for amount, shortfall, status in (("25", "0", "full_size"), ("100", "75", "partial_size"), ("500", "475", "partial_size")):
                packet = await check(amount)
                self.assertEqual(packet["result"]["preview_offer"]["revision"], revision)
                depth = packet["result"]["liquidity"]
                with self.subTest(amount=amount):
                    self.assertEqual(depth["size_status"], status)
                    self.assertEqual(depth["limit_price"], "0.25")
                    self.assertEqual(depth["modeled_average_price"], "0.25")
                    self.assertEqual(depth["modeled_stake_usd"], "25")
                    self.assertEqual(depth["modeled_native_quantity"], "10000")
                    self.assertEqual(depth["unfilled_stake_usd"], shortfall)
                    self.assertEqual(depth["modeled_win_receipt_usd"], "100")
                    self.assertEqual(depth["modeled_win_profit_usd"], "75")
                    self.assertEqual(depth["modeled_loss_usd"], "-25")
                    self.assertEqual(depth["modeled_net_ev"], "0.1")
                    self.assertIsNone(depth["book_source_at"])
                    self.assertEqual(depth["book_received_at"], book["received_at"])
            anchor = packet["quote_anchor"]
            self.assertEqual(export.headers["X-Predict-Quote-Anchor"], anchor)
            for target, status in (("25", "supported"), ("50", "supported"), ("100", "shortage")):
                fixed = await client.post(path, json=dict(query, target_profit_usd=target, quote_anchor=anchor),
                                          headers={"Origin": origin})
                self.assertEqual(fixed.status, 200, await fixed.text())
                packet = await fixed.json()
                self.assertEqual(packet["quote_anchor"], anchor)
                self.assertEqual(packet["provider_requests"], 0)
                self.assertEqual(packet["scheduled_calculations"], 0)
                self.assertEqual(packet["result"]["preview_offer"]["revision"], revision)
                profit = packet["result"]["liquidity"]
                self.assertEqual(profit["target_status"], status)
                self.assertEqual(profit["limit_price"], "0.25")
                self.assertEqual(profit["at_price_liquidity"]["total_purchase_usd"], "25")
                self.assertEqual(profit["at_price_liquidity"]["total_net_win_profit_usd"], "75")
                self.assertEqual(profit["modeled_net_ev"], "0.1" if status == "supported" else None)
            invalid = await client.post(path, json=dict(query, amount="25", target_profit_usd="25"),
                                        headers={"Origin": origin})
            self.assertEqual(invalid.status, 422)
            # Inspecting deeper displayed levels changes the selected amount
            # calculation while retaining exactly the same accepted offer.
            deeper = await check("100", quote_anchor=anchor, price_scope="displayed_depth")
            self.assertEqual(deeper["result"]["preview_offer"]["revision"], revision)
            self.assertEqual(deeper["scheduled_calculations"], 0)
            sized = deeper["result"]["liquidity"]
            self.assertEqual(sized["size_status"], "full_size")
            self.assertEqual(sized["modeled_average_price"], "2/7")
            self.assertEqual(sized["modeled_native_quantity"], "35000")
            self.assertEqual(sized["modeled_loss_usd"], "-100")
            self.assertEqual(sized["modeled_net_ev"], "-0.0375")
            exact = await client.get("/api/research/market", params=dict(query, liquidity="1"))
            self.assertEqual((await exact.json())["quote_anchor"], anchor)

            # Retired tracking requests cannot claim a separate read lane.
            rejected = await client.post(path, json=dict(query, amount="25", follow=True),
                                         headers={"Origin": origin})
            self.assertEqual(rejected.status, 422)
            # Focused board reads remain independent of catalog saturation.
            from app.owned_work import joined_thread

            ordinary_entered = asyncio.Event()
            ordinary_release = asyncio.Event()

            async def hold_full(logger, operation, fn, *args):
                if fn.__name__ == "work" and not ordinary_entered.is_set():
                    ordinary_entered.set()
                    await ordinary_release.wait()
                return await joined_thread(logger, operation, fn, *args)

            with patch("app.owned_work.joined_thread", side_effect=hold_full):
                full = asyncio.create_task(client.get(
                    "/api/research/dashboard", params=dict(view="ranked", live="1"),
                ))
                try:
                    await asyncio.wait_for(ordinary_entered.wait(), 2)
                    focus = await client.get("/api/research/dashboard-live", params={"pins": query["offer_id"]})
                    self.assertFalse(full.done())
                    self.assertEqual(focus.status, 200, await focus.text())
                    self.assertIn("current_valuation", focus.headers["Server-Timing"])
                    self.assertIn("confirmed_venue_books", focus.headers["Server-Timing"])
                    focused_packet = await focus.json()
                    self.assertEqual(focused_packet["provider_requests"], 0)
                    self.assertNotIn("venue_books", focused_packet)
                    summary = focused_packet["confirmed_venue_books"]
                    self.assertEqual(summary["read_at"], focused_packet["read_at"])
                    self.assertEqual(summary["scope"], dict(sport=None, family=None, horizon_seconds=86400))
                    with patch.object(native_trading, "DASHBOARD_LIVE_MAX_BYTES", 1):
                        overflow = await client.get("/api/research/dashboard-live")
                        self.assertEqual(overflow.status, 503)
                        self.assertEqual(overflow.headers["Retry-After"], "1")
                finally:
                    ordinary_release.set()
                    ordinary_response = await full
                self.assertEqual(ordinary_response.status, 200, await ordinary_response.text())
                full_packet = await ordinary_response.json()
                self.assertTrue(full_packet["focused_updates"])
                self.assertEqual(full_packet["confirmed_venue_books"]["read_at"], full_packet["read_at"])
                self.assertIn("venue_books", full_packet)

            received = datetime.now(timezone.utc)
            thin = dict(book, sequence=2, received_at=received.isoformat(),
                        receipts=[dict(book["receipts"][0], received_at=received.isoformat(), sequence=2,
                                       date=format_datetime(received, usegmt=True))],
                        levels=[dict(price=".25", quantity="8000", orders=["8000"]),
                                dict(price=".30", quantity="50000", orders=["50000"])])
            thin_revision = publish(thin, received)
            with self.connect() as db:
                dashboard = native_trading.dashboard(db, at=received, until=received + timedelta(hours=2), view="upcoming")
                (market,) = dashboard["rows"]
            self.assertEqual(market["revision"], thin_revision)
            self.assertEqual(market["eligibility_reason"], "insufficient_model_depth")
            standard = (await check("25", quote_anchor=anchor))["result"]
            self.assertEqual(standard["preview_offer"]["revision"], thin_revision)
            depth = standard["liquidity"]
            self.assertEqual(depth["intended_stake_usd"], "25")
            self.assertEqual(depth["available_purchase_usd"], "20")
            self.assertEqual(depth["size_status"], "partial_size")
            self.assertFalse(depth["full_size_supported"])
            smaller = (await check("10", quote_anchor=anchor))["result"]
            self.assertEqual(smaller["preview_offer"]["revision"], thin_revision)
            self.assertEqual(smaller["preview_offer"]["calculation"]["basis_usd"], "10")
            self.assertEqual(smaller["preview_offer"]["calculation"]["net_ev_percent"], "10")
            self.assertTrue(smaller["liquidity"]["full_size_supported"])
            sweep = (await check("100", quote_anchor=anchor, price_scope="displayed_depth"))["result"]
            self.assertEqual(sweep["preview_offer"]["revision"], thin_revision)
            self.assertEqual(sweep["liquidity"]["available_purchase_usd"], "170")
            self.assertEqual(sweep["liquidity"]["modeled_net_ev"], "-9333/199996")
            with self.connect() as db:
                enabled = fee_mode.set_enabled(db, True)
            standard = (await check("10", quote_anchor=anchor))["result"]
            self.assertEqual(standard["preview_offer"]["revision"], thin_revision)
            self.assertEqual(standard["liquidity"]["fee_mode"]["revision"], enabled["revision"])
            self.assertNotEqual(standard["liquidity"]["modeled_entry_fee_usd"], "0")
            self.assertNotEqual(standard["liquidity"]["modeled_net_ev"], smaller["liquidity"]["modeled_net_ev"])
            with self.connect() as db:
                fee_mode.set_enabled(db, False)

            received = datetime.now(timezone.utc)
            latest = dict(book, sequence=3, received_at=received.isoformat(), source_at=received.isoformat(),
                          levels=[dict(price=".30", quantity="50000")])
            latest_revision = publish(latest, received, reference=None)
            self.assertEqual(await (await client.get("/api/research/market-export", params=query)).read(), frozen)
            with self.connect() as db:
                db.execute("DELETE FROM public.native_trading_snapshot WHERE id=%s", (revision,))
            self.assertEqual((await client.get("/api/research/market-export", params=query)).status, 422)
            changed = await check("100", quote_anchor=anchor)
            self.assertEqual(changed["result"]["preview_offer"]["revision"], latest_revision)
            self.assertIsNone(changed["result"]["preview_offer"]["reference"])
            depth = changed["result"]["liquidity"]
            self.assertEqual(depth["limit_price"], "0.3")
            self.assertEqual(depth["size_status"], "full_size")
            self.assertIsNotNone(depth["modeled_win_receipt_usd"])
            self.assertIsNone(depth["modeled_net_ev"])

            invalid = await client.post(path, json=dict(query, amount="100", quote_anchor=anchor[:-1] + ("1" if anchor[-1] == "0" else "0")),
                                        headers={"Origin": origin})
            self.assertEqual((await invalid.json())["reason"], "dashboard_quote_anchor_expired")
            crossed = await client.post(path, json={**query, "revision": latest_revision, "amount": "100", "quote_anchor": anchor},
                                        headers={"Origin": origin})
            self.assertEqual((await crossed.json())["reason"], "dashboard_quote_anchor_expired")

            received = datetime.now(timezone.utc)
            fee_unknown = dict(latest, sequence=4, received_at=received.isoformat(), source_at=received.isoformat(),
                               fee={"reason": "fee_schedule_unverified"})
            with self.connect() as db:
                fee_mode.set_enabled(db, True)
            publish(fee_unknown, received)
            no_fees = (await check("100", quote_anchor=anchor))["result"]
            self.assertIn("preview_offer", no_fees)
            self.assertEqual(no_fees["liquidity"]["reason"], "fee_schedule_unverified")
            self.assertIsNone(no_fees["liquidity"].get("modeled_stake_usd"))

            received = datetime.now(timezone.utc)
            known_fee = dict(latest, sequence=5, received_at=received.isoformat(), source_at=received.isoformat(),
                             levels=[dict(price=".25", quantity="10000", orders=["10000"])],
                             fee={**book["fee"], "coefficient": ".03"})
            publish(known_fee, received)
            charged = (await check("100", quote_anchor=anchor))["result"]["liquidity"]
            self.assertTrue(charged["fee_mode"]["enabled"])
            self.assertEqual(charged["modeled_entry_fee_usd"], "0.5625")
            self.assertEqual(charged["modeled_stake_usd"], "25.5625")
            self.assertEqual(charged["modeled_win_receipt_usd"], "100")
            self.assertEqual(charged["modeled_win_profit_usd"], "74.4375")

            received = datetime.now(timezone.utc)
            fragmented = dict(known_fee, sequence=6, received_at=received.isoformat(), source_at=received.isoformat(),
                              levels=[dict(price=".25", quantity="10000")])
            publish(fragmented, received, reference={**fair, "probability": ".2558"})
            uncertain = (await check("100", quote_anchor=anchor))["result"]["liquidity"]
            self.assertEqual(uncertain["reason"], "fee_rounding_ambiguous")
            self.assertEqual(uncertain["size_status"], "unknown")
            self.assertEqual(uncertain["available_purchase_usd"], "25")
            self.assertFalse(any(key.startswith("modeled_") for key in uncertain))

            received = datetime.now(timezone.utc)
            incompatible = dict(latest, sequence=7, received_at=received.isoformat(), source_at=received.isoformat(),
                                contract={**latest["contract"], "settlement": {**latest["contract"]["settlement"], "rule_id": "different"}})
            publish(incompatible, received)
            gap = (await check("100", quote_anchor=anchor))["result"]
            self.assertNotIn("preview_offer", gap)
            self.assertIsNone(gap["liquidity_evidence"])
            self.assertEqual(gap["liquidity"]["reason"], "native_identity_changed")

            received = datetime.now(timezone.utc)
            withdrawn = dict(latest, sequence=8, received_at=received.isoformat(), source_at=received.isoformat(),
                             levels=[], reason="native_market_withdrawn")
            publish(withdrawn, received)
            unavailable = (await check("100", quote_anchor=anchor))["result"]
            self.assertNotIn("preview_offer", unavailable)
            self.assertIsNone(unavailable["liquidity_evidence"])
            self.assertEqual(unavailable["liquidity"]["reason"], "native_market_withdrawn")
            withdrawn = (await check("25", quote_anchor=anchor))["result"]
            self.assertEqual(withdrawn["liquidity"]["reason"], "native_market_withdrawn")
            self.assertNotIn("preview_offer", withdrawn)

            received = datetime.now(timezone.utc)
            recovered = dict(known_fee, sequence=9, received_at=received.isoformat(), source_at=received.isoformat())
            new_revision = publish(recovered, received)
            self.assertEqual((await check("100", quote_anchor=anchor))["result"]["preview_offer"]["revision"], new_revision)

    async def test_focused_dashboard_matches_exact_live_state_and_reports_withdrawals(self):
        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            source, book = native_book(db, at)
            book["valid_until"] = (at + timedelta(seconds=5)).isoformat()
            self.assertEqual(native_trading.publish(db, {"one": book}, at=at)["published"], 1)
            offer = db.execute("SELECT id FROM public.native_trading_offer").fetchone()["id"]

            def projection(when, *, focused=False, **selection):
                packet = native_trading.dashboard(
                    db, at=when, until=when + native_trading.HORIZON, focused=focused,
                    live_projection=True, pins=[offer], **selection,
                )
                packet.update(native_trading.dashboard_books(
                    db, at=when, sport=selection.get("sport"), family=selection.get("family"),
                    focused=focused, timings={},
                ))
                return packet

            def novig(packet):
                return next(value for value in packet["confirmed_venue_books"]["venues"] if value["venue"] == "novig")

            for enabled in (True, False):
                fee_mode.set_enabled(db, enabled)
                for selection in (
                    dict(view="upcoming", min_depth_usd="20", search=source["title"]),
                    dict(view="ranked", min_depth_usd="50", odds_max=200),
                ):
                    full = projection(at, **selection)
                    with patch.object(native_trading_dashboard, "_retained_dashboard_depth",
                                      side_effect=AssertionError("focused read cannot scan retained history")):
                        focus = projection(at, focused=True, **selection)
                    self.assertEqual(focus["filters"], full["filters"])
                    self.assertEqual(focus["fee_mode"], full["fee_mode"])
                    self.assertEqual(focus["tracked_offers"], full["tracked_offers"])
                    self.assertEqual(focus["positive_offers"], full["positive_offers"])
                    self.assertEqual(focus["confirmed_venue_books"], full["confirmed_venue_books"])
                    self.assertEqual(novig(focus)["confirmed_priced_markets"], 1)
                # A real fee change invalidates captured fee evidence until the
                # ordered writer republishes the offer under the selected mode.
                if enabled:
                    self.assertTrue(focus["fee_mode"]["enabled"])
                else:
                    self.assertFalse(focus["fee_mode"]["enabled"])

            fee_mode.set_enabled(db, True)
            refreshed_at = at + timedelta(milliseconds=100)
            book = dict(book, received_at=refreshed_at.isoformat(), sequence=11)
            self.assertEqual(native_trading.publish(db, {"one": book}, at=refreshed_at)["published"], 1)
            positive = projection(refreshed_at, focused=True)
            (live,) = positive["positive_offers"]
            self.assertEqual(stamp(live["ranked_until"]), stamp(source["scheduled_start"]))
            self.assertEqual(novig(positive), dict(venue="novig", confirmed_priced_markets=1,
                                                   next_expiry_at=live["ranked_until"]))
            other_sport = projection(refreshed_at, focused=True, sport="NFL")
            self.assertEqual(other_sport["positive_offers"], [])
            self.assertEqual(other_sport["tracked_offers"], positive["tracked_offers"])
            self.assertEqual(novig(other_sport)["confirmed_priced_markets"], 0)
            outside_ranking = projection(refreshed_at, focused=True, venue="kalshi", family="spread",
                                         min_depth_usd="10000", odds_max=100)
            self.assertEqual(outside_ranking["positive_offers"], [])
            self.assertEqual(novig(outside_ranking)["confirmed_priced_markets"], 1)
            saved = db.execute(
                "SELECT payload->'reference' reference FROM native_trading_snapshot WHERE id=%s",
                (live["revision"],),
            ).fetchone()["reference"]
            source_id = (saved.get("required_input_prices") or saved["prices"])[0]["input_id"]
            self.assertEqual(db.execute(
                """UPDATE sgo_quote_revision SET facts=jsonb_set(facts,'{available}','false')
                   WHERE id=%s AND is_current""",
                (source_id,),
            ).rowcount, 1)
            missing_ref = projection(refreshed_at, focused=True)
            self.assertEqual(missing_ref["positive_offers"], [])
            self.assertEqual(novig(missing_ref)["confirmed_priced_markets"], 1)
            (still_exact,) = missing_ref["tracked_offers"]
            self.assertEqual(still_exact["revision"], live["revision"])
            self.assertEqual(still_exact["eligibility_reason"], "reference_withdrawn")
            db.execute(
                """UPDATE sgo_quote_revision SET facts=jsonb_set(facts,'{available}','true')
                   WHERE id=%s AND is_current""",
                (source_id,),
            )

            quiet = projection(at + timedelta(seconds=5), focused=True)
            self.assertEqual(quiet["positive_offers"], positive["positive_offers"])
            self.assertEqual(novig(quiet), novig(positive))
            self.assertEqual(quiet["tracked_offers"][0]["display"]["posted_odds"], live["display"]["posted_odds"])
            self.assertEqual(quiet["tracked_offers"][0]["calculation"], live["calculation"])

            when = at + timedelta(seconds=6)
            restored = dict(book, received_at=when.isoformat(), source_at=when.isoformat(), sequence=12,
                            valid_until=(when + timedelta(seconds=5)).isoformat(),
                            levels=[dict(price=".70", quantity="200000")])
            self.assertEqual(native_trading.publish(db, {"one": restored}, at=when)["published"], 1)
            negative = projection(when, focused=True)
            self.assertEqual(negative["positive_offers"], [])
            self.assertEqual(novig(negative)["confirmed_priced_markets"], 1)
            (current,) = negative["tracked_offers"]
            self.assertEqual(current["id"], live["id"])
            self.assertNotEqual(current["revision"], live["revision"])
            self.assertEqual(current["calculation"]["status"], "negative")

            when += timedelta(seconds=1)
            withdrawn = dict(restored, received_at=when.isoformat(), source_at=when.isoformat(),
                             sequence=13, reason="native_market_withdrawn", levels=[])
            self.assertEqual(native_trading.publish(db, {"one": withdrawn}, at=when)["published"], 1)
            stopped = projection(when, focused=True)
            self.assertEqual(stopped["positive_offers"], [])
            self.assertEqual(novig(stopped)["confirmed_priced_markets"], 0)
            (current,) = stopped["tracked_offers"]
            self.assertEqual(current["eligibility_reason"], "native_market_withdrawn")
            self.assertIsNone(current["calculation"]["net_ev_percent"])

    async def test_exact_quote_uses_remaining_depth_then_distinguishes_confirmed_empty(self):
        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            _, book = native_book(db, at)
            book["levels"].append(dict(price=".30", quantity="200000"))
            native_trading.publish(db, {"one": book}, at=at)
            target = db.execute("SELECT id FROM native_trading_offer").fetchone()["id"]

            def focused(when):
                options = dict(at=when, until=when + native_trading.HORIZON, view="upcoming",
                               focused=True, live_projection=True, pins=[target])
                result = native_trading.dashboard(db, **options)
                counts = native_trading.dashboard_books(db, at=when, sport=None, family=None,
                                                       focused=True, timings={})
                novig = next(row["confirmed_priced_markets"]
                             for row in counts["confirmed_venue_books"]["venues"] if row["venue"] == "novig")
                return result["tracked_offers"][0], novig

            quiet_at = at + timedelta(minutes=16)
            original, count = focused(quiet_at)
            self.assertEqual(count, 1)
            self.assertEqual(original["posted"]["native_price_probability"], "0.25")
            query = dict(offer_id=target, amount="25",
                         **{key: original[key] for key in ("pull_id", "market_id", "revision")})
            preview = native_trading.detail(db, query, at=quiet_at, stake="25")
            self.assertEqual(preview["liquidity"]["size_status"], "full_size")
            self.assertEqual(preview["preview_offer"]["posted"], original["posted"])
            frozen = native_trading.detail(db, query, at=at, frozen=True)

            at = quiet_at + timedelta(seconds=1)
            changed = dict(book, sequence=11, valid_until=(at + timedelta(seconds=5)).isoformat(),
                           received_at=at.isoformat(), source_at=at.isoformat(), levels=book["levels"][1:])
            native_trading.publish(db, {"one": changed}, at=at)
            remaining, count = focused(at)
            self.assertEqual(count, 1)
            self.assertEqual(remaining["posted"]["native_price_probability"], "0.3")
            updated = native_trading.detail(db, query, at=at, stake="25")
            self.assertEqual(updated["preview_offer"]["revision"], remaining["revision"])
            self.assertEqual(updated["liquidity"]["size_status"], "full_size")

            at += timedelta(seconds=1)
            # Missing/incomplete depth is not an authoritative zero.
            partial = dict(changed, sequence=12, received_at=at.isoformat(), source_at=at.isoformat(),
                           levels=[], complete=False)
            self.assertEqual(native_trading.publish(db, {"one": partial}, at=at)["published"], 0)
            unchanged, count = focused(at)
            self.assertEqual(count, 1)
            self.assertEqual(unchanged["revision"], remaining["revision"])
            self.assertEqual(unchanged["posted"], remaining["posted"])
            native_trading.publish(db, {"one": dict(partial, complete=True)}, at=at)
            empty, count = focused(at)
            self.assertEqual(count, 0)
            self.assertEqual(empty["eligibility_reason"], "confirmed_empty")
            self.assertIsNone(empty["display"]["posted_odds"])
            checked = native_trading.detail(db, query, at=at, stake="25")
            self.assertEqual(checked["liquidity"]["size_status"], "confirmed_empty")
            self.assertEqual(native_trading.detail(db, query, at=at, frozen=True), frozen)

    async def test_dashboard_defaults_require_depth_at_exact_odds_and_rank_numeric_ev(
        self,
    ):
        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            _, original = native_book(db, at)
            event = original["_record"]["event"]
            observations = {}
            for key, side, price, quantity in (
                ("longest", "home", ".25", "20000"),
                ("shortest", "away", ".75", "20000"),
                ("too_long", "home", ".165", "20000"),
                ("too_short", "away", ".835", "20000"),
                ("thin_at_quote", "home", ".25", "9999"),
            ):
                line = "-1.5" if side == "home" else "1.5"
                quote = record(
                    "novig",
                    event,
                    key,
                    key + "-outcome",
                    "buy",
                    "spread",
                    side,
                    line,
                    settlement={},
                    main=True,
                )
                book = deepcopy(original)
                book.update(
                    market_id=key,
                    outcome_id=key + "-outcome",
                    _record=quote,
                    levels=[dict(price=price, quantity=quantity)],
                )
                book["contract"].update(expected(quote))
                if key == "thin_at_quote":
                    book["levels"].append(dict(price=".30", quantity="200000"))
                observations[key] = book
            self.assertEqual(
                native_trading.publish(db, observations, at=at)["published"], 5
            )
            scope = dict(at=at, until=at + native_trading.HORIZON)

            board = native_trading.dashboard(db, **scope)
            self.assertEqual(
                board["filters"], dict(min_depth_usd="1", odds_min=-500, odds_max=500)
            )
            self.assertEqual(
                board["valuation_coverage"],
                dict(
                    priced=5,
                    in_odds_range=3,
                    at_price_minimum=3,
                    current_reference=3,
                    modeled=2,
                ),
            )
            self.assertEqual(
                [row["native_source"]["native_market_id"] for row in board["rows"]],
                ["longest", "shortest"],
            )
            first, last = board["rows"]
            self.assertEqual(first["calculation"]["status"], "positive")
            self.assertEqual(last["calculation"]["status"], "negative")
            self.assertEqual(
                [row["display"]["posted_odds"] for row in (first, last)],
                ["+300", "-300"],
            )
            self.assertTrue(
                all(
                    row["dashboard_depth"]["full_size_supported"]
                    for row in (first, last)
                )
            )
            self.assertTrue(
                all(row["calculation"]["basis_usd"] == "25" for row in (first, last))
            )
            self.assertFalse(any(row["other_quotes"] for row in (first, last)))
            (shortest,) = native_trading.dashboard(db, **scope, odds_max=200)["rows"]
            self.assertEqual(shortest["native_source"]["native_market_id"], "shortest")

            all_quotes = native_trading.dashboard(db, **scope, view="all")
            later = at + timedelta(seconds=16)
            quiet_scope = dict(at=later, until=later + native_trading.HORIZON)
            quiet = native_trading.dashboard(db, **quiet_scope, view="all")
            self.assertEqual(quiet["rows"], all_quotes["rows"])
            ranked = native_trading.dashboard(db, **quiet_scope)
            self.assertEqual((ranked["total"], ranked["live_total"]), (2, 2))
            self.assertEqual(ranked["valuation_coverage"], board["valuation_coverage"])
            for live, retained in zip(board["rows"], ranked["rows"], strict=True):
                self.assertEqual(retained["book_status"], "fresh")
                for key in ("display", "posted", "times", "revision", "ranked_bet_id"):
                    self.assertEqual(retained[key], live[key])
                self.assertEqual(retained["dashboard_depth"]["available_purchase_usd"],
                                 live["dashboard_depth"]["available_purchase_usd"])

            upcoming = native_trading.dashboard(db, **quiet_scope, view="upcoming",
                                                live_projection=True, pins=[first["id"]])
            self.assertEqual(upcoming["positive_offers"][0]["id"], first["id"])
            self.assertEqual(upcoming["valuation_coverage"]["modeled"], 2)
            self.assertEqual(upcoming["tracked_offers"][0]["revision"], first["revision"])

            (thin,) = [quote for row in native_trading.dashboard(db, **scope, view="upcoming")["rows"]
                       for quote in (row, *row["other_quotes"])
                       if quote["native_source"]["native_market_id"] == "thin_at_quote"]
            self.assertEqual(thin["eligibility_reason"], "insufficient_model_depth")
            self.assertEqual(thin["display"]["posted_odds"], "+300")
            self.assertTrue(thin["display"]["fair_odds"])
            # The discovery ladder priced more than the top level. That
            # number cannot be displayed as a $25 comparison at this ask.
            self.assertIsNone(thin["calculation"]["net_ev_percent"])
            self.assertFalse(thin["liquidity"]["full_size_supported"])
            self.assertIsNone(thin["liquidity"].get("modeled_fee_usd"))

    async def test_ranked_uses_latest_venue_slots_through_replacement_and_withdrawal(
        self,
    ):
        from app.comparison.native_observation import PMUS_STREAM

        at = stamp(AT)
        with self.connect() as db, db.transaction(force_rollback=True):
            self.ingest(db, page())
            source, original = native_book(db, at)
            fees = {
                "kalshi": dict(
                    model="kalshi_direct_taker_order", coefficient=".07", schedule_revision="reviewed-fixture",
                ),
                "polymarket_us": dict(
                    model="polymarket_us_standard_taker_bound", coefficient=".11", schedule_revision="reviewed-fixture"
                ),
                "prophetx": dict(
                    model="prophetx_market_commission",
                    rate=".02",
                    rounding="nearest_cent_profit_then_commission",
                    schedule_revision="fixture",
                ),
            }
            books = {}
            for venue, price in (
                ("novig", ".25"),
                ("kalshi", ".30"),
                ("polymarket_us", ".35"),
                ("prophetx", ".40"),
            ):
                book = deepcopy(original)
                selection = book["_record"]
                selection["event"]["provider"] = venue
                selection["event"]["id"] = f"{venue}-fixture-event"
                selection["quote"]["venue"] = venue
                selection["quote"]["source"].update(
                    provider=venue, native_event_id=selection["event"]["id"]
                )
                book.update(
                    venue=venue,
                    event_id=selection["event"]["id"],
                    levels=[dict(price=price, quantity="200000")],
                    price_bands=[[".01", ".99", ".01"]],
                    payout_usd="0.01" if venue == "novig" else "1",
                    fee=fees.get(venue, book["fee"]),
                )
                book["contract"].update(expected(selection))
                book["contract"]["settlement"].update(
                    shortened_game="void",
                    forfeit="void",
                    void="refund",
                    void_payout="1",
                )
                if venue == "prophetx":
                    book.update(
                        quantity_unit="usd_stake",
                        quantity_increment="0.01",
                        quantity_minimum="1",
                        legal_prices=[price],
                    )
                elif venue == "polymarket_us":
                    book["quantity_increment"] = "0.01"
                    book["receipts"] = [dict(source=PMUS_STREAM)]
                books[venue] = book
            self.assertEqual(native_trading.publish(db, books, at=at)["published"], 4)

            def rows(when, **filters):
                result = native_trading.dashboard(
                    db, at=when, until=when + native_trading.HORIZON, **filters
                )
                if not result["rows"]:
                    return []
                (quote,) = result["rows"]
                return [quote, *quote["other_quotes"]]

            live = rows(at)
            self.assertEqual([quote["venue"] for quote in live], list(books))
            self.assertEqual(len({quote["ranked_bet_id"] for quote in live}), 1)

            def replace(venue, when, **changes):
                replacement = dict(
                    books[venue],
                    received_at=when.isoformat(),
                    source_at=when.isoformat(),
                    sequence=11,
                    valid_until=(when + timedelta(seconds=20)).isoformat(),
                )
                self.assertEqual(
                    native_trading.publish(
                        db, {venue: dict(replacement, **changes)}, at=when
                    )["published"],
                    1,
                )

            expected_venues = set(books)
            for venue, seconds, changes in (
                ("novig", 3, dict(levels=[dict(price=".25", quantity="100")])),
                ("kalshi", 5, dict(levels=[], reason="native_market_withdrawn")),
                ("prophetx", 7, dict(levels=[], reason="native_market_halted")),
            ):
                when = at + timedelta(seconds=seconds)
                replace(venue, when, **changes)
                expected_venues.remove(venue)
                self.assertEqual({quote["venue"] for quote in rows(when, search=source["title"])},
                                 expected_venues)
                self.assertEqual(rows(when, venue=venue, min_depth_usd="26"), [])

            expired = at + timedelta(seconds=20)
            self.assertEqual({quote["venue"] for quote in rows(expired)}, {"polymarket_us"})
            (senior,) = rows(expired, venue="polymarket_us")
            self.assertEqual(senior["book_status"], "fresh")
            self.assertEqual(senior["revision"], live[2]["revision"])
            original_detail = {
                key: senior[key] for key in ("pull_id", "market_id", "revision")
            }
            original_detail["offer_id"] = senior["id"]

            recovery = expired + timedelta(seconds=1)
            replace(
                "polymarket_us", recovery, levels=[dict(price=".41", quantity="200")]
            )
            restored = rows(recovery)
            self.assertEqual(restored[0]["venue"], "polymarket_us")
            self.assertEqual(restored[0]["id"], senior["id"])
            self.assertNotEqual(restored[0]["revision"], senior["revision"])
            self.assertEqual(sum(quote["id"] == senior["id"] for quote in restored), 1)
            self.assertEqual(
                native_trading.detail(db, original_detail, at=recovery, frozen=True)[
                    "native_offer"
                ]["row"]["revision"],
                senior["revision"],
            )


    async def test_dashboard_paginates_exact_groups_before_loading_their_revisions(
        self,
    ):
        at = stamp(AT)
        with self.connect() as db:
            self.ingest(db, page())
            source, fresh = native_book(db, at)
            books = {"fresh": fresh}
            for name, line, overtime in (
                ("same-bet", "-1.5", None),
                ("different-bet", "-2.5", None),
                ("regulation-only", "-1.5", "excluded"),
            ):
                stale = deepcopy(fresh)
                stale.update(
                    market_id=name,
                    valid_until=(at + timedelta(seconds=1)).isoformat(),
                    source_at=(at - timedelta(seconds=4)).isoformat(),
                    received_at=(at - timedelta(seconds=1)).isoformat(),
                )
                record = stale["_record"]
                record["quote"]["source"].update(
                    native_market_id=name, native_line=line
                )
                record["selection"]["signed_line"] = line
                stale["contract"].update(expected(record))
                if overtime:
                    stale["contract"]["settlement"]["overtime"] = overtime
                books[name] = stale
            self.assertEqual(native_trading.publish(db, books, at=at)["published"], 4)
            scope = dict(at=at, until=at + native_trading.HORIZON, view="all", limit=1)
            first = native_trading.dashboard(db, **scope)
            second = native_trading.dashboard(db, **scope, offset=1)
            third = native_trading.dashboard(db, **scope, offset=2)
            self.assertEqual((first["total"], second["total"], third["total"]), (3, 3, 3))
            (row,) = first["rows"]
            (other,) = row["other_quotes"]
            self.assertEqual(row["book_status"], "fresh")
            self.assertEqual(other["book_status"], "fresh")
            self.assertEqual(other["native_source"]["native_market_id"], "same-bet")
            self.assertNotEqual(other["revision"], row["revision"])
            separate = [row for packet in (second, third) for row in packet["rows"]]
            self.assertEqual({row["native_source"]["native_market_id"] for row in separate},
                             {"different-bet", "regulation-only"})
            self.assertTrue(all(not row["other_quotes"] for row in separate))

            fresh_scope = dict(scope, view="fresh", search=source["title"])
            fresh_view = native_trading.dashboard(db, **fresh_scope)
            self.assertEqual(fresh_view["total"], 3)
            self.assertEqual(len(fresh_view["rows"][0]["other_quotes"]), 1)
            self.assertEqual(
                native_trading.dashboard(
                    db, **dict(fresh_scope, search="No matching team")
                )["total"],
                0,
            )
            oldest = native_trading.dashboard(db, **scope, sort="oldest")
            newest = native_trading.dashboard(db, **scope, sort="newest")
            self.assertIn(oldest["rows"][0]["native_source"]["native_market_id"],
                          {"different-bet", "regulation-only"})
            self.assertEqual(
                newest["rows"][0]["native_source"]["native_market_id"],
                "native-fixture-market",
            )

            from app.dashboard.dashboard_snapshot import DEFAULT_VIEW, DashboardSnapshot

            published = native_trading.dashboard(db, at=at, until=at + native_trading.HORIZON,
                                                 view="upcoming", worktable=True)
            snapshot = DashboardSnapshot(dict(published, read_at=at.isoformat()))
            scoped = dict(DEFAULT_VIEW, view="fresh", search=source["title"], limit=1)
            combined = set()
            for offset in range(3):
                packet = snapshot.select(source["competition"], "spread", "novig",
                                         **dict(scoped, offset=offset))
                self.assertEqual(packet["total"], 3)
                row, = packet["rows"]
                combined.update(quote["native_source"]["native_market_id"]
                                for quote in (row, *row["other_quotes"]))
            self.assertEqual(combined, {book["market_id"] for book in books.values()})
            self.assertEqual(snapshot.select("NHL", None, None, **scoped)["rows"], [])

    async def test_coverage_reports_empty_venues_and_scoped_access_gaps(self):
        at = stamp(AT)
        with self.connect() as db:
            status = dict(background_work=dict(progress=dict(dashboard_depth=dict(
                access_gaps={"prophetx": "prophetx_market_data_entitlement_denied"},
                league_access_gaps={"prophetx": {"NBA": "prophetx_tournament_id_unverified"}},
                feed_activity={"kalshi": {"last_success_at": at.isoformat()}},
        ))), worker_health=dict(feeds=[
            dict(provider="novig", owner="dashboard_collector", state="failed", reason="ValueError"),
            dict(provider="novig", owner="fee_catalog", state="receiving", reason=None),
        ]))
            with db.transaction(force_rollback=True):
                db.execute("DELETE FROM data_runtime")
                db.execute("""INSERT INTO data_runtime
                    (runtime_id,owner_pid,started_at,heartbeat_at,state,config,source_status,dispatch,
                     status,fingerprint,paused_sources,global_stopped)
                    VALUES ('coverage-test',1,%s,%s,'running','{}','{}',true,%s,'fixture','["kalshi"]',false)""",
                    (at, at, Jsonb(status)))
                all_venues = native_trading.coverage(db, at=at, sport="NBA")
                self.assertEqual(len(all_venues["coverage"]), 4)
                self.assertTrue(all(row["opportunities"] == 0 and row["ev_eligible"] == 0
                                    for row in all_venues["coverage"]))
                self.assertEqual(all_venues["access"]["kalshi"]["collection"], "source_paused")
                self.assertEqual(all_venues["access"]["kalshi"]["activity"], {"last_success_at": at.isoformat()})
                self.assertEqual(all_venues["access"]["novig"]["activity"],
                                 dict(state="failed", reason="ValueError"))
                self.assertEqual(all_venues["access"]["prophetx"], dict(
                    reason="prophetx_market_data_entitlement_denied", collection=None,
                    leagues={"NBA": "prophetx_tournament_id_unverified"},
                ))
                selected = native_trading.coverage(db, at=at, sport="NFL", venue="prophetx")
                self.assertEqual([row["venue"] for row in selected["coverage"]], ["prophetx"])
                self.assertEqual(selected["access"]["prophetx"]["leagues"], {})
                self.assertEqual(selected["provider_requests"], 0)
                self.ingest(db, page())
                _, book = native_book(db, at)
                observations = {}
                for state, changes in {
                    "stale": dict(valid_until=at.isoformat(), received_at=(at - timedelta(seconds=1)).isoformat()),
                    "unobserved": dict(levels=[], complete=False, received_at=None, valid_until=None),
                    "empty": dict(levels=[], complete=True),
                    "fee": dict(fee={"reason": "fee_schedule_unverified"}),
                }.items():
                    marked = deepcopy(book)
                    marked.update(market_id=state, **changes)
                    marked["_record"]["quote"]["source"]["native_market_id"] = state
                    observations[state] = marked
                self.assertEqual(native_trading.publish(db, observations, at=at)["published"], 4)
                (live,) = native_trading.coverage(db, at=at, venue="novig")["coverage"]
                self.assertEqual((live["opportunities"], live["exact_matches"], live["fresh_books"]), (4, 4, 2))
                for reason in ("book_unobserved", "confirmed_empty", "fee_schedule_unverified", "native_book_confirmation_expired"):
                    self.assertEqual(live["reasons"][reason], 1)
                books = {row['venue']: row for row in native_trading.fresh_books(db, at=at,
                    until=at + native_trading.HORIZON)}
                (expiry,) = books['novig']['expiries']
                self.assertEqual((stamp(expiry['at']), expiry['count']), (stamp(book['contract']['starts_at']), 2))
                self.assertEqual(books['kalshi']['access']['collection'], 'source_paused')
                self.assertEqual(books['prophetx']['access']['reason'], 'prophetx_market_data_entitlement_denied')
                self.assertFalse(any(row['expiries'] for row in native_trading.fresh_books(db, at=at,
                    until=at + native_trading.HORIZON, family='total')))

    async def test_novig_links_retained_spread_roles_with_matching_kickoff(self):
        from app.collection.native_trading_identity import link
        from app.comparison.sgo_native_binding import capture_catalog
        from app.storage import sgo_native_catalog
        from tests.test_sgo_native_binding import AWAY, EVENT, EVENT_PATH, HOME, MARKETS_PATH, fixture, receipt

        observed = stamp(AT)
        at = observed + timedelta(minutes=50)
        source_id = 'fixture-college-typed-roles'
        data = page()
        game = data['data'][0]
        game.update(eventID=source_id, leagueID='NCAAB', links={'bookmakers': {
            'novig': f'https://novig.com/event-markets/{EVENT}/sportsgameodds',
        }})
        game['teams']['home']['names']['long'] = 'San Diego State'
        game['teams']['away']['names']['long'] = 'Texas Tech Red Raiders'
        for odd in game['odds'].values():
            outcome = HOME if odd['sideID'] == 'home' else AWAY
            odd['byBookmaker']['novig'] = dict(odd['byBookmaker']['fanduel'],
                deeplink=f'https://novig.com/events/{outcome}/sportsgameodds')
        _, official, spread = fixture()
        official.update(league='NCAAB', startsTs=int(stamp(game['status']['startsAt']).timestamp() * 1000))
        spread.update(startsTs=official['startsTs'], strike='-1.5')
        spread['outcomes'][0]['name'] = 'TTU +1.5'
        spread['outcomes'][1]['name'] = 'SDSU -1.5'

        with self.connect() as db:
            self.ingest(db, data)
            (sgo_id, native_id, linked_outcomes, frame), = sgo_native_catalog.targets(db, at=observed)
            witness = capture_catalog(sgo_id, native_id, official, receipt(EVENT_PATH, AT),
                [(dict(items=[spread]), receipt(MARKETS_PATH, AT))], linked_outcomes, sgo_frame=frame)
            self.assertLess(stamp(witness['expires_at']), at)
            # An earlier schedule-only current row has no typed link even
            # though the accepted frame and official catalog now have it.
            db.execute("""UPDATE current_event SET facts=facts-'shared_provider_ids'
                WHERE provider='sportsgameodds' AND native_event_id=%s""", (source_id,))
            source, book = native_book(db, at)
            subjects = witness['subject_roles']
            self.assertEqual(set(subjects), {'home', 'away'})
            event = native_event('novig', EVENT, 'NCAAB', source['scheduled_start'],
                {role: 'novig:team:' + subject for role, subject in subjects.items()},
                dict(home='SDSU', away='TTU'),
                proof=dict(method='documented_home_handicap_and_both_native_subject_ids', subjects=subjects))
            row = record('novig', event, spread['marketId'], HOME, 'buy', 'spread', 'home', '-1.5', settlement={})
            book.update(event_id=EVENT, market_id=spread['marketId'], outcome_id=HOME,
                        opposite_outcome_id=AWAY, _record=row)
            book['contract'] = dict(book['contract'], **expected(row))
            self.assertEqual(native_trading.publish(db, {'retained': book}, at=at)['published'], 1)

            def saved():
                return db.execute('''SELECT game_link,book,net_ev,reference_valid_until
                    FROM native_trading_offer WHERE native_event_id=%s''', (EVENT,)).fetchone()

            before_role = saved()
            self.assertEqual(before_role['game_link']['status'], 'unresolved')
            self.assertIsNone(before_role['net_ev'])
            from app.storage.native_trading_sgo_publication import drain_identity

            sgo_native_catalog.write(db, source_id, witness)
            self.assertEqual(drain_identity(db, at=at)['published'], 1)
            original = saved()
            self.assertEqual(original['book'], before_role['book'])
            self.assertEqual(original['game_link']['sgo_event_id'], source_id)
            self.assertGreater(original['net_ev'], 0)
            self.assertEqual(original['reference_valid_until'], stamp(source['scheduled_start']))
            self.assertFalse(db.execute("""SELECT facts ? 'shared_provider_ids' has_link FROM current_event
                WHERE provider='sportsgameodds' AND native_event_id=%s""", (source_id,)).fetchone()['has_link'])

            # A source correction or contradictory role never borrows the
            # old typed link. A present typed ID retains its explicit authority.
            with db.transaction(force_rollback=True):
                db.execute("""UPDATE current_event SET facts=jsonb_set(facts,'{shared_provider_ids}',%s)
                    WHERE provider='sportsgameodds' AND native_event_id=%s""",
                    (Jsonb({'novig_event': 'another-typed-event'}), source_id))
                (conflict,) = native_trading.anchors(db, at, novig_events={EVENT},
                                                   novig_starts=(source['scheduled_start'],))
                self.assertEqual(link(event, [conflict], prior=original['game_link'])['reason'],
                                 'occurrence_identity_conflict')
            for label in ('Another team', None):
                with db.transaction(force_rollback=True):
                    db.execute("""UPDATE sgo_event_evidence SET facts=jsonb_set(facts,'{event_context,teams,home}',%s)
                        WHERE kind='frame' AND event_id=%s""", (Jsonb({'name': label} if label else None), source_id))
                    (conflict,) = native_trading.anchors(db, at, novig_events={EVENT},
                                                       novig_starts=(source['scheduled_start'],))
                    self.assertEqual(link(event, [conflict])['reason'], 'occurrence_unmatched')
            fresh = deepcopy(data)
            for odd in fresh['data'][0]['odds'].values():
                for price in odd['byBookmaker'].values():
                    price['lastUpdatedAt'] = (at - timedelta(seconds=2)).isoformat()
            with patch('tests.pregame_fixture.AT', at.isoformat()):
                self.ingest(db, fresh)
            self.assertEqual(native_trading.publish(db, {'retained': book}, at=at)['published'], 1)
            valued = saved()
            self.assertGreater(valued['net_ev'], 0)
            self.assertGreater(valued['reference_valid_until'], at)
            self.assertEqual(valued['book'], original['book'])
            self.assertEqual(valued['game_link']['sgo_start'], source['scheduled_start'])
            self.assertEqual(valued['game_link']['method'], 'typed_source_event_and_retained_subject_roles')
            self.assertEqual(valued['game_link']['evidence']['novig_subject_roles']['sgo_frame'], frame)
            (shown,) = native_trading.dashboard(db, at=at, until=at + timedelta(hours=1),
                                                venue='novig', sport='NCAAB')['rows']
            self.assertEqual(shown['calculation']['status'], 'positive')

            (anchor,) = native_trading.anchors(db, at, novig_events={EVENT})
            swapped = deepcopy(event)
            swapped.update(home=event['away'], away=event['home'])
            swapped['native_role_evidence']['subjects'] = dict(home=subjects['away'], away=subjects['home'])
            wrong_team = dict(event, home='NCAAB:M:D1:NCAA306')
            wrong_date = dict(event, scheduled_start=(stamp(source['scheduled_start']) + timedelta(minutes=1)).isoformat())
            for contradictory in (swapped, wrong_team, wrong_date):
                rejected = link(contradictory, [anchor])
                self.assertEqual(rejected['reason'], 'occurrence_identity_conflict')
                self.assertEqual(rejected['evidence']['candidate_rejections'], {source_id: 'team_role_conflict'})
            missing_link = deepcopy(anchor)
            missing_link['event'].pop('shared_provider_ids')
            self.assertEqual(link(event, [missing_link])['reason'], 'occurrence_unmatched')
            duplicate = deepcopy(anchor)
            duplicate['event']['id'] = 'other-sgo-event'
            duplicate['novig_subject_roles']['sgo_event_id'] = 'other-sgo-event'
            duplicate['canonical_game_id'] = 'source:sportsgameodds:other-sgo-event'
            self.assertEqual(link(event, [anchor, duplicate])['reason'], 'ambiguous_occurrence')

    async def test_native_and_sgo_commit_share_order_and_keep_latest_native_book(self):
        at = stamp(AT)
        original = page()
        for odd in original["data"][0]["odds"].values():
            odd["byBookmaker"].pop("draftkings", None)
        with self.connect() as db:
            self.ingest(db, original)
            source, older = native_book(db, at)
        newer_at = at + timedelta(seconds=1)
        newer = dict(
            older,
            sequence=11,
            source_at=(newer_at - timedelta(seconds=2)).isoformat(),
            received_at=newer_at.isoformat(),
        )
        owner = SimpleNamespace(
            service=SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=[]),
            _near_checkpoint=lambda: False,
        )
        trader = NativeTrading(owner, connector=self.connect, now=lambda: newer_at)

        async with asyncio.timeout(5):
            with self.connect() as native:
                native.execute(
                    "SELECT pg_advisory_lock(%s)", (native_trading.PUBLICATION_LOCK,)
                )
                waiting = asyncio.create_task(trader.save({"older": older}))
                while not native.execute(
                    "SELECT EXISTS (SELECT FROM pg_locks WHERE locktype='advisory' "
                    "AND database=(SELECT oid FROM pg_database WHERE datname=current_database()) "
                    "AND objid=%s AND NOT granted) AS waiting",
                    (native_trading.PUBLICATION_LOCK,),
                ).fetchone()["waiting"]:
                    await asyncio.sleep(0.01)
                self.assertEqual(
                    native_trading.publish(native, {"newer": newer}, at=newer_at)["published"], 1
                )

                def admit():
                    with self.connect() as sgo:
                        with patch("tests.pregame_fixture.AT", newer_at.isoformat()):
                            self.ingest(sgo, page())

                sportsbook = asyncio.create_task(asyncio.to_thread(admit))
            self.assertTrue(await waiting)
            await sportsbook
            with self.connect() as reader:
                current = reader.execute(
                    "SELECT book,game_link,book_valid_until,reference_valid_until FROM public.native_trading_offer"
                ).fetchone()
                self.assertEqual(current["book"]["sequence"], 11)
                self.assertEqual(current["book_valid_until"], stamp(source["scheduled_start"]))
                self.assertEqual(current["game_link"]["sgo_event_id"], source["id"])
                self.assertEqual(current["game_link"]["status"], "matched")
                self.assertEqual(
                    reader.execute("SELECT count(*) AS n FROM public.native_trading_snapshot").fetchone()["n"], 2
                )
                self.assertIsNotNone(current["reference_valid_until"])

    async def test_native_publication_has_capacity_during_protected_late_checkpoint(self):
        from app.collection import current_storage_policy as storage
        from app.research import records
        from app.storage import receipt_audit

        def shared_allocations(db):
            # Database size includes transient PostgreSQL files. Check every
            # shared table separately so space released elsewhere cannot mask
            # growth in a heap, index or TOAST relation during publication.
            return {r['relname']: r['bytes'] for r in db.execute("""
                SELECT relname, pg_total_relation_size(oid) AS bytes FROM pg_class
                WHERE relnamespace='public'::regnamespace AND relkind='r'
                  AND NOT (relname=ANY(%s))""", (list(storage.BOARD_TABLES),))}

        at = stamp(AT)
        due = at
        owner = SimpleNamespace(
            service=SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=[]),
            _near_checkpoint=lambda: True,
        )
        trader = NativeTrading(owner, connector=self.connect, now=lambda: at)
        with self.connect() as db:
            self.ingest(db, page())
            _, book = native_book(db, at)
            db.execute("""INSERT INTO public.ev_experiment_record(id,kind,refs,payload,payload_bytes)
                VALUES('native-lock-policy','policy','{}','{}',2),
                      ('native-lock-schedule','schedule','{}','{}',2)""")
            db.execute("""INSERT INTO public.ev_experiment_game
                (id,policy_id,provider,source_event_id,event,discovered_at,first_observed_at,schedule_id)
                VALUES('native-lock-game','native-lock-policy','sportsgameodds','event','{}',%s,%s,'native-lock-schedule')""",
                (at, at))
            db.execute("""INSERT INTO public.ev_experiment_task(game_id,checkpoint,schedule_id,target_at,deadline_at)
                VALUES('native-lock-game','late','native-lock-schedule',%s,%s)""",
                (due, due + timedelta(minutes=1)))
            # An empty audit table allocates its first pages on this write.
            # Allocate the gap counter before measuring the full shared store.
            gap_query = """SELECT occurrences FROM public.receipt_audit_gap
                           WHERE source='novig' AND boundary='publication' AND reason='storage_capacity'"""
            receipt_audit.gap(db, 'novig', 'publication', 'storage_capacity', 1)
            gaps = db.execute(gap_query).fetchone()['occurrences']
            allocations = shared_allocations(db)
            shared_before = storage.sql_usage(db)
            board_before = storage.board_sql_usage(db)
            with db.transaction():
                db.execute('SELECT pg_advisory_xact_lock(%s)', (records.LOCK,))
                with patch.object(storage, 'SQL_BYTE_CAP', shared_before), patch.object(
                    receipt_audit, 'SQL_BYTE_CAP', shared_before
                ):
                    self.assertTrue(await trader.save({"book": book}))
        self.assertIsNone(trader.progress["reason"])
        with self.connect() as db:
            task = db.execute("SELECT state,target_at,result_id FROM public.ev_experiment_task "
                              "WHERE game_id='native-lock-game'").fetchone()
            self.assertEqual(task, dict(state="pending", target_at=due, result_id=None))
            self.assertEqual(db.execute("SELECT count(*) AS n FROM public.native_trading_offer").fetchone()["n"], 1)
            self.assertGreater(storage.board_sql_usage(db), board_before)
            self.assertLessEqual(storage.sql_usage(db), shared_before)
            self.assertEqual(shared_allocations(db), allocations)
            self.assertIsNone(db.execute("""SELECT 1 FROM public.receipt_audit_use a
                JOIN public.native_trading_offer o ON o.snapshot_id=a.revision""").fetchone())
            self.assertEqual(db.execute(gap_query).fetchone()['occurrences'], gaps + 1)

    def _fill_snapshot_budget(self, db, at):
        # The hosted 4 GiB logical pool exceeds int4. Each individual
        # snapshot remains within the same 512 KiB limit as a real writer.
        count, extra = divmod(native_trading.SNAPSHOT_BUDGET, native_trading.MAX_SNAPSHOT_BYTES)
        self.assertEqual(extra, 0)
        db.execute("""INSERT INTO native_trading_snapshot(id, offer_id, created_at, payload_bytes, payload)
            SELECT 'filler-' || i, 'fixture-' || i, %s, %s, '{}'::jsonb
            FROM generate_series(1, %s) i""", (at, native_trading.MAX_SNAPSHOT_BYTES, count))
        return count

    async def test_storage_pressure_rotates_only_aged_superseded_evidence(self):
        at = stamp(AT)
        with self.connect() as db:
            count = self._fill_snapshot_budget(db, at - timedelta(minutes=3))
            db.execute(
                """INSERT INTO public.native_trading_snapshot
                (id,offer_id,created_at,payload_bytes,payload) VALUES
                ('recent','current',%s,1024,'{}')""",
                (at,),
            )
            report = native_trading.publish(db, {"fixture": {}}, at=at)
            self.assertEqual(report["state"], "ready")
            remaining = db.execute("""SELECT count(*) FILTER (WHERE id='recent') AS recent,
                count(*) FILTER (WHERE id<>'recent') AS old FROM native_trading_snapshot""").fetchone()
            self.assertEqual(remaining, dict(recent=1, old=max(0, count - 1024)))

    async def test_storage_pressure_skips_heads_and_protected_prefix_before_batch_limit(self):
        at = stamp(AT)
        with self.connect() as db:
            self.ingest(db, page())
            _, book = native_book(db, at)
            native_trading.publish(db, {"book": book}, at=at)
            head = db.execute("SELECT snapshot_id FROM native_trading_offer").fetchone()['snapshot_id']
            db.execute("UPDATE native_trading_snapshot SET created_at=%s WHERE id=%s",
                       (at-timedelta(minutes=6), head))
            count = self._fill_snapshot_budget(db, at - timedelta(seconds=119))
            # One eligible historical image protects every later successor.
            db.execute("""INSERT INTO native_trading_snapshot VALUES
                ('image','shown',%s,1024,%s),('recent','other',%s,1,'{}')""",
                (at-timedelta(seconds=240),
                 Jsonb(dict(reference={},book=dict(levels=[[1,1]],valid_until=at.isoformat()))),
                 at-timedelta(seconds=119)))
            db.execute("""INSERT INTO native_trading_snapshot
                SELECT 'successor-'||i,'shown',%s,1,'{}'::jsonb FROM generate_series(1,1025) i
                UNION ALL SELECT 'eligible-'||lpad(i::text,4,'0'),'other',%s,1,'{}'::jsonb
                FROM generate_series(1,1025) i""", (at-timedelta(seconds=180),at-timedelta(seconds=120)))
            native_trading.publish(db, {"fixture": {}}, at=at)
            retained = {row['id'] for row in db.execute("SELECT id FROM native_trading_snapshot")}
            self.assertEqual(retained, {head,'image','recent','eligible-1025'} |
                             {f'filler-{n}' for n in range(1, count+1)} |
                             {f'successor-{n}' for n in range(1,1026)})

    async def asyncSetUp(self):
        await super().asyncSetUp()
        with self.connect() as db:
            db.execute(
                "TRUNCATE native_trading_offer,native_trading_book_summary,native_trading_snapshot,native_trading_sgo_game"
            )
            db.execute(
                "DELETE FROM public.delivery_clock WHERE provider='sportsgameodds'"
            )

    async def test_later_monitor_page_revalues_same_book_in_source_commit(
        self,
    ):
        from app.storage.delivery_clocks import sgo_admitted

        at = stamp(AT)
        now = at + timedelta(seconds=3)
        fixture = page()
        for odd in fixture["data"][0]["odds"].values():
            odd["byBookmaker"].pop("draftkings", None)
        with self.connect() as db:
            self.ingest(db, fixture)
            source, book = native_book(db, at)
            native_trading.publish(db, {"book": book}, at=at)
            original = db.execute("SELECT * FROM native_trading_offer").fetchone()
            self.assertIsNone(original["reference_valid_until"])
            self.assertEqual(original["game_link"]["sgo_event_id"], source["id"])
            with db.transaction():
                for pull, requested, received in (
                    (
                        "monitor-first",
                        at - timedelta(minutes=1),
                        at - timedelta(seconds=3),
                    ),
                    (
                        "checkpoint-newer",
                        at - timedelta(seconds=2),
                        at - timedelta(seconds=1),
                    ),
                ):
                    db.execute(
                        """INSERT INTO market_pull(pull_id,requested_at,request_scope,state)
                        VALUES(%s,%s,'{}','in_progress')""",
                        (pull, requested),
                    )
                    db.execute(
                        """INSERT INTO market_pull_receipt
                        (pull_id,attempt_id,receipt_sha256,received_at,membership)
                        VALUES(%s,%s,'fixture',%s,'{}')""",
                        (pull, pull, received),
                    )

        with self.connect() as db, db.transaction():
            with patch('tests.pregame_fixture.AT', now.isoformat()):
                self.ingest(db, page())
            sgo_admitted(db, [source["competition"]], now)
            db.execute(
                """INSERT INTO market_pull_receipt
                (pull_id,attempt_id,receipt_sha256,received_at,membership)
                VALUES('monitor-first','monitor-later','fixture',%s,'{}')""",
                (now,),
            )
        with self.connect() as db:
            updated = db.execute("SELECT * FROM native_trading_offer").fetchone()
            newest_pull = db.execute(
                "SELECT pull_id FROM market_pull ORDER BY started_order DESC LIMIT 1"
            ).fetchone()
            self.assertEqual(newest_pull["pull_id"], "checkpoint-newer")
            self.assertEqual(updated["book"], original["book"])
            self.assertEqual(updated["book_valid_until"], original["book_valid_until"])
            self.assertGreater(updated["reference_valid_until"], now)
            self.assertGreater(updated["net_ev"], 0)
            (shown,) = native_trading.dashboard(
                db, at=now, until=now + timedelta(hours=24)
            )["rows"]
            self.assertEqual(shown["times"]["source_at"], book["source_at"])

    async def test_sgo_anchor_keeps_first_valid_identity_and_separates_independent_events(
        self,
    ):
        at = stamp(AT)
        with self.connect() as db:
            self.ingest(db, page())

            def legacy(pull, event, state, game):
                db.execute(
                    """INSERT INTO market_pull(pull_id,requested_at,request_scope,state)
                    VALUES(%s,%s,'{}',%s)""",
                    (pull, at, state),
                )
                db.execute(
                    """INSERT INTO market_pull_scope(pull_id,event_id,family,state,coverage,snapshot)
                    VALUES(%s,%s,'spread',%s,'{}',%s)""",
                    (pull, event, state, Jsonb(dict(canonical_game_id=game))),
                )

            legacy("cancelled", "event", "cancelled", "canonical:discarded")
            legacy("original", "event", "complete", "canonical:original")
            legacy("rescheduled", "event", "complete", "canonical:new-clock")
            (first,) = native_trading.anchors(db, at)
            self.assertEqual(first["canonical_game_id"], "canonical:original")
            db.execute("""INSERT INTO native_trading_sgo_game(sgo_event_id,canonical_game_id)
                VALUES('event','canonical:original')""")
            same_teams = page()
            same_teams["data"][0]["eventID"] = "another-game"
            self.ingest(db, same_teams)
            legacy("legacy-collision", "another-game", "complete", "canonical:original")
            result = {
                r["event"]["id"]: r["canonical_game_id"]
                for r in native_trading.anchors(db, at)
            }
            self.assertEqual(
                result,
                {
                    "event": "canonical:original",
                    "another-game": "source:sportsgameodds:another-game",
                },
            )
            db.execute("""UPDATE public.current_event SET facts=jsonb_set(facts,'{status}','{"cancelled":true}')
                WHERE provider='sportsgameodds' AND native_event_id='event'""")
            self.assertEqual(
                [r["event"]["id"] for r in native_trading.anchors(db, at)],
                ["another-game"],
            )

    async def test_native_alternate_publication_is_idempotent_and_evidence_is_passive(
        self,
    ):
        at = stamp(AT)
        with self.connect() as db:
            self.ingest(db, page())
            source, book = native_book(db, at)
            before = db.execute(
                "SELECT id,revision FROM public.sgo_quote_revision ORDER BY id,revision"
            ).fetchall()
            self.assertEqual(
                native_trading.publish(db, {"one": book}, at=at)["published"], 1
            )
            self.assertEqual(
                db.execute(
                    "SELECT sgo_event_id,canonical_game_id FROM native_trading_sgo_game"
                ).fetchone(),
                dict(
                    sgo_event_id=source["id"],
                    canonical_game_id="source:sportsgameodds:" + source["id"],
                ),
            )
            self.assertEqual(
                native_trading.publish(db, {"one": deepcopy(book)}, at=at)["published"],
                0,
            )
            self.assertEqual(
                db.execute("SELECT count(*) n FROM native_trading_snapshot").fetchone()[
                    "n"
                ],
                1,
            )
            observed = db.execute("SELECT * FROM native_trading_offer").fetchone()
            changed = dict(
                book,
                sequence=9,
                source_at=(at - timedelta(seconds=3)).isoformat(),
                received_at=(at + timedelta(seconds=1)).isoformat(),
            )
            native_trading.publish(db, {"older": changed}, at=at + timedelta(seconds=1))
            current = db.execute("SELECT * FROM native_trading_offer").fetchone()
            self.assertEqual(current["book"], observed["book"])
            self.assertEqual(current["book_valid_until"], observed["book_valid_until"])
            with db.transaction():
                db.execute("SET TRANSACTION READ ONLY")
                board = native_trading.dashboard(
                    db, at=at, until=at + timedelta(hours=24), view="all"
                )
                (shown,) = board["rows"]
                self.assertEqual(shown["posted"]["value"], "0.0025")
                self.assertEqual(shown["native_source"]["provider"], "novig")
                query = {
                    key: shown[key] for key in ("market_id", "pull_id", "revision")
                }
                query["offer_id"] = shown["id"]
                detail = native_trading.detail(
                    db, dict(query, amount="25"), at=at, stake="25"
                )
                self.assertEqual(detail["liquidity"]["intended_stake_usd"], "25")
                self.assertEqual(
                    detail["native_offer"]["row"]["revision"], shown["revision"]
                )
                self.assertEqual(
                    detail["liquidity_evidence"]["outcome_id"], "native-fixture-outcome"
                )
                census = native_trading.coverage(db, at=at)
                self.assertEqual(census["total"], 1)
                self.assertEqual(census["coverage"][0]["unique_books"], 1)
                exported = native_trading.detail(db, query, at=at, frozen=True)

                quiet_at = stamp(book["valid_until"]) + timedelta(minutes=16)
                (quiet,) = native_trading.dashboard(
                    db, at=quiet_at, until=quiet_at + native_trading.HORIZON, view="all"
                )["rows"]
                self.assertEqual(quiet["book_status"], "fresh")
                self.assertEqual(quiet["posted"], shown["posted"])
                self.assertEqual(quiet["saved_quote"]["calculation"], shown["saved_quote"]["calculation"])
                self.assertEqual(quiet["calculation"], shown["saved_quote"]["calculation"])
                quiet_detail = native_trading.detail(db, dict(query, amount="25"), at=quiet_at, stake="25")
                self.assertEqual(quiet_detail["liquidity"]["size_status"], "full_size")
                self.assertEqual(quiet_detail["liquidity_evidence"]["valid_until"], book["valid_until"])
                kickoff = stamp(book["contract"]["starts_at"])
                self.assertEqual(native_trading.dashboard(
                    db, at=kickoff, until=kickoff + native_trading.HORIZON, view="all"
                )["rows"], [])

            later = at + timedelta(seconds=2)
            refreshed = dict(
                book,
                levels=[dict(price=".30", quantity="200000")],
                sequence=11,
                source_at=later.isoformat(),
                received_at=later.isoformat(),
            )
            self.assertEqual(
                native_trading.publish(db, {"newer": refreshed}, at=later)["published"],
                1,
            )
            preview_at = later + timedelta(seconds=1)
            updated = native_trading.detail(
                db, dict(query, amount="25"), at=preview_at, stake="25"
            )
            self.assertEqual(updated["native_offer"]["book"]["sequence"], 10)
            self.assertEqual(updated["liquidity_evidence"]["sequence"], 11)
            self.assertEqual(stamp(updated["liquidity"]["published_at"]), later)
            self.assertEqual(stamp(updated["liquidity"]["as_of"]), preview_at)
            self.assertEqual(
                updated["preview_offer"]["posted"]["native_price_probability"], "0.3"
            )
            self.assertEqual(updated["liquidity"]["best_level_purchase_usd"], "600")
            self.assertNotEqual(updated["preview_offer"]["revision"], query["revision"])
            self.assertEqual(
                native_trading.detail(db, query, at=later, frozen=True), exported
            )

            later += timedelta(seconds=1)
            changed_rules = deepcopy(refreshed)
            changed_rules.update(
                sequence=12, source_at=later.isoformat(), received_at=later.isoformat()
            )
            changed_rules["contract"]["settlement"]["rule_id"] = "changed-fixture-rule"
            self.assertEqual(
                native_trading.publish(db, {"changed_rules": changed_rules}, at=later)[
                    "published"
                ],
                1,
            )
            rejected = native_trading.detail(
                db, dict(query, amount="25"), at=later, stake="25"
            )
            self.assertEqual(rejected["liquidity"]["reason"], "native_identity_changed")
            self.assertIsNone(rejected["liquidity_evidence"])
            (now_shown,) = native_trading.dashboard(
                db, at=later, until=later + timedelta(hours=24), view="all"
            )["rows"]
            current_query = dict(
                query, revision=now_shown["revision"], pull_id=now_shown["pull_id"]
            )
            db.execute(
                """UPDATE public.current_event SET facts=jsonb_set(facts,'{status}','{"live":true}')
                WHERE provider='sportsgameodds' AND native_event_id=%s""",
                (exported["native_offer"]["game_link"]["sgo_event_id"],),
            )
            closed = native_trading.detail(
                db, dict(current_query, amount="25"), at=later, stake="25"
            )
            self.assertEqual(closed["liquidity"]["reason"], "native_game_started")
            self.assertNotIn("preview_offer", closed)
            later += timedelta(seconds=1)
            still_open_at_venue = dict(
                changed_rules,
                sequence=13,
                source_at=later.isoformat(),
                received_at=later.isoformat(),
            )
            self.assertEqual(
                native_trading.publish(
                    db, {"delayed_venue": still_open_at_venue}, at=later
                )["published"],
                1,
            )
            self.assertEqual(
                db.execute(
                    "SELECT game_link->>'sgo_event_id' AS event FROM native_trading_offer"
                ).fetchone()["event"],
                source["id"],
            )
            self.assertEqual(
                native_trading.dashboard(
                    db, at=later, until=later + timedelta(hours=24), view="all"
                )["rows"],
                [],
            )
            self.assertEqual(
                native_trading.detail(db, query, at=later, frozen=True), exported
            )
            self.assertEqual(
                before,
                db.execute(
                    "SELECT id,revision FROM public.sgo_quote_revision ORDER BY id,revision"
                ).fetchall(),
            )


@skipUnless(SOCKET, "Disposable PostgreSQL required")
class VenuePublicationSQL(PregameFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.now = stamp(AT)
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set(), runtime_id="fixture")
        self.writer = NativeTrading(SimpleNamespace(service=service), connector=self.connect, now=lambda: self.now)
        with self.connect() as db:
            db.execute("TRUNCATE native_trading_offer,native_trading_snapshot,native_trading_sgo_game CASCADE")
            self.ingest(db, page())
            self.book = exchange_book(db, self.now, "kalshi")
            self.book["scheduled_start"] = (self.now + timedelta(minutes=25)).isoformat()

    async def test_cleanup_yields_and_rechecks_authority_without_moving_the_horizon(self):
        at = self.now
        with self.connect() as db:
            self.assertTrue(await self.writer.save({"first": self.book}))
            db.execute("""INSERT INTO native_trading_snapshot
                SELECT 'expired-' || n, 'old', %s::timestamptz, 2, '{}'::jsonb
                FROM generate_series(1,3) n""", (at,))
            self.now = at + native_trading.DASHBOARD_EVIDENCE_AGE
            cutoff = self.now
            with patch.object(native_trading, "SNAPSHOT_PRUNE_BATCH", 2):
                first = self.writer._write_maintenance()
                self.assertEqual(first['retired'], 2)
                self.assertTrue(first['prune_pending'])
                self.assertIsNone(self.writer.last_pruned)
                # Another owner of the slot can make progress before the next deletion.
                with db.transaction():
                    db.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
                    self.assertIs(self.writer._write_maintenance(), False)
                self.writer.owner.service.globally_stopped = True
                self.assertIs(self.writer._write_maintenance(), False)
                self.writer.owner.service.globally_stopped = False
                self.now += timedelta(seconds=2)
                db.execute("""INSERT INTO native_trading_snapshot
                    VALUES ('next-pass','old',%s,2,'{}')""", (at + timedelta(seconds=1),))
                with patch('app.storage.native_trading_sgo_publication.drain_references',
                           return_value=dict(published=1)) as reference:
                    self.assertEqual(self.writer._write_maintenance()['published'], 1)
                    self.assertEqual(self.writer.snapshot_prune_at, cutoff)
                    self.assertEqual(self.writer._write_maintenance()['retired'], 1)
                    reference.assert_called_once()
                self.assertEqual(self.writer.last_pruned, self.now)
                self.assertIsNone(self.writer.snapshot_prune_at)
                rows = db.execute("""SELECT id FROM native_trading_snapshot
                    WHERE id NOT IN (SELECT snapshot_id FROM native_trading_offer)""").fetchall()
                self.assertEqual(rows, [dict(id='next-pass')])
                self.assertEqual(db.execute("SELECT count(*) n FROM native_trading_offer").fetchone()['n'], 1)

    async def test_partial_capacity_assigns_each_side_and_retries_only_the_suffix(self):
        from app.storage.current_rows import contract_id

        books = {}
        markets = [f"capacity-{n}" for n in range(26)]
        proof = dict(receipt_id="kalshi:capacity", status=200, sha256="f" * 64, received_at=AT,
                     _audit_members=markets, _audit_member_count=len(markets))
        for market in markets:
            book = deepcopy(self.book)
            book["receipts"] = [proof]
            book["market_id"] = book["_record"]["quote"]["source"]["native_market_id"] = market
            book["contract"].update(expected(book["_record"]))
            books[contract_id(book["_record"])] = book

        with self.connect() as db:
            with db.transaction(force_rollback=True):
                native_trading.publish(db, dict(list(books.items())[:6]), at=self.now)
                budget = db.execute("SELECT sum(payload_bytes)::bigint n FROM native_trading_snapshot").fetchone()["n"]
            committed, outcomes, timing = {}, {}, {}
            with patch.object(native_trading, 'SNAPSHOT_BUDGET', budget + 2 * native_trading.MAX_SNAPSHOT_BYTES):
                self.assertFalse(await self.writer.save(books, committed=committed, outcomes=outcomes, timing=timing))
            self.assertEqual(timing["exclusive_retry"], native_trading.SERIAL_REQUIRED)
            self.assertEqual(list(committed), list(books)[:6])
            self.assertEqual({key for key, row in outcomes.items() if row["disposition"] == "accepted"}, set(committed))
            pending = {key: books[key] for key, row in outcomes.items() if row["disposition"] == "deferred"}
            self.assertEqual(set(pending), set(books) - set(committed))
            self.assertEqual({outcomes[key]["reason"] for key in pending}, {"native_snapshot_capacity"})
            self.assertEqual(db.execute("SELECT count(*) n FROM native_trading_snapshot").fetchone()["n"], 6)
            await self.writer.flush_receipts("kalshi")
            items = db.execute("""SELECT locator,disposition,reason FROM receipt_audit_item
                                   WHERE receipt_id='kalshi:capacity'""").fetchall()
            self.assertEqual({i['locator'] for i in items if i['disposition'] == 'accepted'}, set(markets[:6]))
            self.assertEqual({i['locator'] for i in items if i['disposition'] == 'deferred'}, set(markets[6:]))
            self.assertTrue(await self.writer.save(pending, committed=committed))
            self.assertEqual(set(committed), set(books))
            self.assertEqual(db.execute("SELECT count(*) n FROM native_trading_snapshot").fetchone()["n"], 26)

    async def test_conflict_releases_session_and_reads_new_head_before_retry(self):
        from psycopg.errors import SerializationFailure
        from app.collection.runtime_status import AUTHORITY_LOCK

        worker = self.writer
        publish = native_trading.publish
        calls = []
        original = self.book
        newer = deepcopy(original)
        later = self.now + timedelta(seconds=1)
        newer.update(sequence=11, source_at=later.isoformat(), received_at=later.isoformat())
        newer['levels'][0]['price'] = '.55'

        def conflict(db, observations, **options):
            calls.append((db.info.backend_pid, options.get("exchange")))
            if len(calls) == 1:
                # Leave a real uncommitted change for rollback to remove.
                db.execute("INSERT INTO native_trading_sgo_game VALUES ('rolled-back', 'never-visible')")
                raise SerializationFailure("simulated simultaneous registration")
            return publish(db, observations, **options)

        write = worker.write

        def intervening(batch, **options):
            if calls:
                with self.connect() as probe:
                    with probe.transaction():
                        for lock in (native_trading.PUBLICATION_LOCK, native_trading.EXCHANGE_LOCKS["kalshi"], AUTHORITY_LOCK):
                            self.assertTrue(probe.execute("SELECT pg_try_advisory_xact_lock(%s) ok", (lock,)).fetchone()["ok"])
                        self.assertFalse(probe.execute("SELECT 1 FROM native_trading_sgo_game").fetchone())
                    self.now = later
                    publish(probe, {"fresh": newer}, at=later)
            return write(batch, **options)

        committed, outcomes, timing = {}, {}, {}
        with patch.object(native_trading, "publish", side_effect=conflict), patch.object(worker, "write", intervening):
            self.assertTrue(await worker.save({"late": original}, committed=committed, outcomes=outcomes, timing=timing))
        self.assertEqual([item[1] for item in calls], ["kalshi", None])
        self.assertNotEqual(calls[0][0], calls[1][0])
        self.assertEqual(timing["exclusive_retry"], "native_publication_serialization_conflict")
        self.assertEqual(outcomes["late"]["reason"], "native_book_not_adopted")
        self.assertFalse(committed)
        with self.connect() as db:
            self.assertEqual(db.execute("SELECT book FROM native_trading_offer").fetchone()["book"]["sequence"], 11)
            self.assertEqual(db.execute("SELECT count(*) n FROM native_trading_snapshot").fetchone()["n"], 1)

    async def test_serial_fallback_rechecks_expiry_after_a_conflict(self):
        from psycopg.errors import SerializationFailure

        self.writer.exchange_writers = 1
        self.book["terms_valid_until"] = (self.now + timedelta(seconds=1)).isoformat()
        publish = native_trading.publish
        attempts = []

        def conflict(db, observations, **options):
            attempts.append(db.info.backend_pid)
            if len(attempts) == 1:
                self.now += timedelta(seconds=2)
                raise SerializationFailure("conflict during serial admission")
            return publish(db, observations, **options)

        outcomes, committed = {}, {}
        with patch.object(native_trading, "publish", side_effect=conflict):
            saved = await self.writer.save({"late": self.book}, outcomes=outcomes, committed=committed)
        self.assertFalse(saved)
        self.assertFalse(committed)
        self.assertEqual(outcomes["late"]["reason"], "native_book_expired")
        self.assertEqual(len(attempts), 1)
        with self.connect() as db:
            self.assertFalse(db.execute("SELECT 1 FROM native_trading_offer").fetchone())

    async def test_multirow_matches_ordered_heads_history_and_withdrawals(self):
        books = {}
        for number in range(native_trading.PUBLICATION_BATCH):
            book = deepcopy(self.book)
            book["market_id"] = book["_record"]["quote"]["source"]["native_market_id"] = f"ordered-{number}"
            book["contract"].update(expected(book["_record"]))
            books[number] = book
        with self.connect() as db:
            native_trading.publish(db, {"seed": books[0]}, at=self.now)
            later = self.now + timedelta(seconds=1)
            for number, book in books.items():
                book.update(sequence=11, source_at=later.isoformat(), received_at=later.isoformat())
                if number % 4 == 0:
                    book.update(reason="native_market_withdrawn", levels=[])

            def submit(exchange):
                timing = {}
                with db.transaction(force_rollback=True):
                    result = native_trading.publish(db, books, at=later, timing=timing, exchange=exchange)
                    snapshots = db.execute("SELECT id,payload_bytes,payload FROM native_trading_snapshot ORDER BY id").fetchall()
                    heads = db.execute("SELECT * FROM native_trading_offer ORDER BY id").fetchall()
                    self.assertEqual(len(heads), 24)
                    self.assertEqual(sum(not row["active"] for row in heads), 6)
                    self.assertEqual(len(snapshots), 25)
                    self.assertEqual(timing.get("batched_rows"), 24 if exchange else None)
                    self.assertEqual(len(result["side_outcomes"]), 24)
                    return heads, snapshots, result

            self.assertEqual(submit("kalshi"), submit(None))
            with db.transaction(force_rollback=True):
                timing = {}
                newer = deepcopy(books[1])
                newer.update(sequence=12, received_at=(later + timedelta(seconds=1)).isoformat())
                newer["source_at"] = newer["received_at"]
                newer["levels"][0]["price"] = ".54"
                result = native_trading.publish(db, {"before": books[1], "after": newer},
                                                at=stamp(newer["received_at"]), timing=timing, exchange="kalshi")
                self.assertNotIn("batched_rows", timing)
                self.assertEqual(result["published"], 2)
                self.assertEqual(set(result["side_outcomes"]), {"before", "after"})
                self.assertEqual(db.execute("SELECT book FROM native_trading_offer WHERE native_market_id='ordered-1'")
                                 .fetchone()["book"]["sequence"], 12)

    async def test_capacity_recovery_rechecks_expiry_and_pause_and_never_replays_a_commit(self):
        original = self.writer.write
        for action in ("recover", "pause", "expire", "withdraw", "empty"):
            with self.subTest(action=action), self.connect() as db:
                db.execute("TRUNCATE native_trading_offer,native_trading_snapshot,native_trading_sgo_game CASCADE")
                self.now = stamp(AT)
                self.writer.owner.service.paused_sources = set()
                other = deepcopy(self.book)
                other["market_id"] = other["_record"]["quote"]["source"]["native_market_id"] = "other-market"
                other["contract"].update(expected(other["_record"]))
                other["terms_valid_until"] = (self.now + timedelta(seconds=2)).isoformat()
                if action == "withdraw":
                    other.update(reason="native_market_withdrawn", levels=[])
                elif action == "empty":
                    other.update(complete=True, levels=[])
                with db.transaction(force_rollback=True):
                    native_trading.publish(db, {"first": self.book}, at=self.now)
                    budget = db.execute("SELECT sum(payload_bytes)::bigint n FROM native_trading_snapshot").fetchone()["n"]
                calls = []

                def bounded(batch, **options):
                    calls.append(tuple(batch))
                    if len(calls) <= 2:
                        with patch.object(native_trading, "SNAPSHOT_BUDGET", budget + 2 * native_trading.MAX_SNAPSHOT_BYTES):
                            result = original(batch, **options)
                        if result["published"]:
                            self.now += timedelta(seconds=2)
                            if action == "pause":
                                self.writer.owner.service.paused_sources = {"kalshi"}
                            asyncio_loop.call_soon_threadsafe(self.writer.storage_rotation.set)
                        return result
                    return original(batch, **options)

                asyncio_loop = asyncio.get_running_loop()
                self.writer.storage_rotation = asyncio.Event()
                timing, outcomes, committed = {}, {}, {}
                with patch.object(self.writer, "write", bounded):
                    books = {"first": self.book, "second": other}
                    if action == "recover":
                        other["terms_valid_until"] = (self.now + timedelta(seconds=3)).isoformat()
                    saved = await self.writer.save(books, timing=timing, committed=committed, outcomes=outcomes)
                self.assertEqual(calls, [("first", "second"), ("first", "second"), ("second",)])
                self.assertEqual(timing["capacity_retry_sides"], 1)
                self.assertEqual(saved, action in ("recover", "withdraw", "empty"))
                self.assertEqual(set(committed), set(books) if saved else {"first"})
                self.assertEqual(outcomes["second"]["reason"], {
                    "pause": "native_source_paused", "expire": "native_book_expired",
                    "withdraw": "native_market_withdrawn", "recover": None, "empty": None}[action])
                self.assertEqual(db.execute("SELECT count(*) n FROM native_trading_snapshot").fetchone()["n"],
                                 2 if saved else 1)

    async def test_initial_stream_empty_clears_independent_price_before_reentry(self):
        import json

        from app.collection.native_trading_pmus_stream import DashboardMarketStream

        with self.connect() as db:
            binding = exchange_book(db, self.now, "polymarket_us")
        binding.update(route="line", native_side="Long", reason=None,
                       scheduled_start=(self.now + timedelta(minutes=25)).isoformat(),
                       terms_valid_until=(self.now + timedelta(minutes=1)).isoformat())
        binding.pop("sequence")
        scope = {"side": binding}
        # The database already has a valid independent quote when a
        # subscription's first image arrives with an empty ask.
        self.assertTrue(await self.writer.save(scope))
        with self.connect() as db:
            self.assertEqual(db.execute("SELECT book FROM native_trading_offer").fetchone()["book"]["levels"],
                             binding["levels"])
        stream = self.writer.stream = DashboardMarketStream(now=lambda: self.now, allowed=lambda: True)
        identity = tuple(binding[k] for k in ("event_id", "market_id", "outcome_id", "opposite_outcome_id"))
        stream.wanted_markets["line"] = identity
        for offers in ([], [dict(px=dict(currency="USD", value="0.49"), qty="10")]):
            self.now += timedelta(seconds=1)
            frame = dict(marketSlug="line", state="MARKET_STATE_OPEN", transactTime=self.now.isoformat(),
                         bids=[], offers=offers)
            stream._image(frame, json.dumps(frame).encode(), AT, subscription_id="request", market_identity=identity)

        for expected_levels in ([], [dict(price="49/100", quantity="10")]):
            pending = stream.ready(scope, None, new_only=True)
            committed = {}
            self.assertTrue(await self.writer.save(pending, committed=committed))
            self.assertEqual(committed["side"]["levels"], expected_levels)
            with self.connect() as db:
                self.assertEqual(db.execute("SELECT book FROM native_trading_offer").fetchone()["book"]["levels"],
                                 expected_levels)
            stream.acknowledge(committed)
        self.assertFalse(stream.ready(scope, None, new_only=True))

    async def test_newer_committed_price_releases_stale_removal_without_advancing_cursor(self):
        import json

        from app.collection.native_trading_pmus_stream import DashboardMarketStream

        with self.connect() as db:
            binding = exchange_book(db, self.now, "polymarket_us")
        binding.update(route="line", native_side="Long", reason=None,
                       scheduled_start=(self.now + timedelta(minutes=25)).isoformat(),
                       terms_valid_until=(self.now + timedelta(minutes=1)).isoformat())
        binding.pop("sequence")
        identity = tuple(binding[k] for k in ("event_id", "market_id", "outcome_id", "opposite_outcome_id"))
        scope = {"side": binding}
        stream = self.writer.stream = DashboardMarketStream(now=lambda: self.now, allowed=lambda: True)
        stream.wanted_markets["line"] = identity

        def post(price):
            self.now += timedelta(seconds=1)
            offers = [] if price is None else [dict(px=dict(currency="USD", value=price), qty="10")]
            frame = dict(marketSlug="line", state="MARKET_STATE_OPEN", transactTime=self.now.isoformat(),
                         bids=[], offers=offers)
            stream._image(frame, json.dumps(frame).encode(), AT, subscription_id="request", market_identity=identity)
            return stream.ready(scope, None, new_only=False)

        first = post("0.50")
        stream.acknowledge(first)
        cursor = stream.offered.copy()
        stale = post(None)
        concurrent = post("0.49")
        latest = post("0.48")
        self.assertEqual(stream.ready(scope, None, new_only=True), stale)
        self.assertTrue(await self.writer.save(concurrent))
        committed, outcomes = {}, {}
        self.assertTrue(await self.writer.save(stale, committed=committed, outcomes=outcomes))
        self.assertFalse(committed)
        self.assertEqual(outcomes["side"]["reason"], "native_book_not_adopted")
        self.assertEqual(stream.offered, cursor)
        self.assertEqual(stream.ready(scope, None, new_only=True), latest)
        self.assertTrue(await self.writer.save(latest, committed=committed))
        self.assertEqual(committed, latest)
        with self.connect() as db:
            book = db.execute("SELECT book FROM native_trading_offer").fetchone()["book"]
            self.assertEqual(book["levels"], latest["side"]["levels"])
            self.assertEqual(db.execute("SELECT count(*) n FROM native_trading_snapshot").fetchone()["n"], 2)
        newer_removal = post(None)
        self.assertTrue(await self.writer.save(stale))
        self.assertEqual(stream.ready(scope, None, new_only=True), newer_removal)

    async def test_queued_book_uses_reference_generation_after_lock_acquisition(self):
        from app.storage.native_trading_sgo_publication import queue_page

        async_loop = asyncio.get_running_loop()
        waiting = asyncio.Event()
        original = self.writer.write

        def announce(*args, **kwargs):
            async_loop.call_soon_threadsafe(waiting.set)
            return original(*args, **kwargs)

        with self.connect() as db:
            event = db.execute("SELECT native_event_id FROM current_event WHERE provider='sportsgameodds'").fetchone()

            def change(number):
                queue_page(db, [dict(event_id=event["native_event_id"], material=True, kind="confirmed")],
                           received_at=self.now, receipt_sha256=str(number).zfill(64))
                return db.execute("SELECT revision FROM native_trading_reference_pending WHERE event_id=%s",
                                  (event["native_event_id"],)).fetchone()["revision"]

            with db.transaction():
                before = change(205)
                self.assertEqual(native_trading.publish(db, {"seed": self.book}, at=self.now)["published"], 1)
            self.now += timedelta(seconds=1)
            book = dict(self.book, sequence=11, source_at=self.now.isoformat(), received_at=self.now.isoformat())
            with patch.object(self.writer, "write", announce):
                with db.transaction():
                    db.execute("SELECT pg_advisory_xact_lock(%s)", (native_trading.PUBLICATION_LOCK,))
                    pending = asyncio.create_task(self.writer.save({"incoming": book}))
                    await asyncio.wait_for(waiting.wait(), 2)
                    after = change(206)
                    self.assertFalse(pending.done())
                self.assertTrue(await asyncio.wait_for(pending, 3))
            self.assertNotEqual(before, after)
            head = db.execute("""SELECT o.game_link->>'reference_delivery_revision' AS active,
                s.payload->>'reference_delivery_revision' AS frozen FROM native_trading_offer o
                JOIN native_trading_snapshot s ON o.snapshot_id=s.id""").fetchone()
            self.assertEqual(head, dict(active=after, frozen=after))
            self.assertEqual(db.execute("""SELECT count(*) n FROM native_trading_snapshot
                WHERE payload->>'reference_delivery_revision'=%s""", (before,)).fetchone()["n"], 1)

    async def test_two_first_venue_writers_register_one_game_after_leaving_shared_transactions(self):
        from threading import Barrier

        rendezvous = Barrier(2, timeout=5)
        self.writer.exchange_writers = 2
        with self.connect() as db:
            other = exchange_book(db, self.now, "polymarket_us")
        other["scheduled_start"] = self.book["scheduled_start"]
        books = {"kalshi": self.book, "polymarket_us": other}
        timings = {key: {} for key in books}
        turns = {key: [] for key in books}
        publish = native_trading.publish

        def simultaneous(db, batch, **options):
            key = next(iter(batch))
            turns[key].append((options.get("exchange"), db.info.backend_pid))
            if options.get("exchange"):
                # Both owned sessions hold their own venue lock and have
                # opened a repeatable-read snapshot before either registers.
                self.assertIsNone(db.execute("SELECT 1 FROM native_trading_sgo_game").fetchone())
                rendezvous.wait()
            return publish(db, batch, **options)

        with patch.object(native_trading, "publish", simultaneous):
            results = await asyncio.gather(*(self.writer.save({key: book}, timing=timings[key])
                                             for key, book in books.items()))
        self.assertEqual(results, [True, True])
        for key, pair in turns.items():
            self.assertEqual([venue for venue, _ in pair], [key, None])
            self.assertNotEqual(pair[0][1], pair[1][1])
            self.assertEqual(timings[key]["exclusive_retry"], native_trading.SERIAL_REQUIRED)
        with self.connect() as db:
            pids = [pid for pair in turns.values() for _, pid in pair]
            self.assertIsNone(db.execute("SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=ANY(%s)",
                                         (pids,)).fetchone())
            self.assertEqual(db.execute("SELECT count(*) n FROM native_trading_sgo_game").fetchone()["n"], 1)
            self.assertEqual(db.execute("SELECT count(*) n FROM native_trading_snapshot").fetchone()["n"], 2)
            heads = db.execute("SELECT venue,canonical_game_id FROM native_trading_offer").fetchall()
            self.assertEqual({row["venue"] for row in heads}, set(books))
            self.assertEqual(len({row["canonical_game_id"] for row in heads}), 1)
