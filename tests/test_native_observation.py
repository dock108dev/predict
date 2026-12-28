import asyncio
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.comparison.native_observation import PMUS_STREAM, STREAM_GAP, adopt, clock, dashboard_http_clock, revision
from app.collection.native_trading import NativeTrading
from app.collection.novig_experiment_depth import PublicBookDepth
from app.collection.official_experiment_depth import _adopt_cutoff_book, _retained_paper_book
from app.storage.store import stamp
from tests.test_liquidity_execution import admitted


def book():
    return dict(admitted((".25", 5000)), sequence=10)


@pytest.mark.parametrize(
    "reason", ["throttled", "native_book_capacity", "timeout", "stale", "source_paused"]
)
def test_failed_or_deferred_refresh_preserves_original_book(reason):
    previous = book()
    assert (
        adopt(previous, dict(previous, reason=reason, levels=[], sequence=11))
        is previous
    )


def test_repeated_payload_never_renews_expiry_or_replaces_original_clocks():
    previous = book()
    repeated = dict(
        previous, received_at="2026-11-27T23:50:00Z", valid_until="2026-11-27T23:50:30Z"
    )
    assert revision(previous) == revision(repeated)
    assert adopt(previous, repeated) is previous


def test_dashboard_can_reconfirm_unchanged_http_book_with_a_new_cache_origin():
    previous = dict(book(), source_at=None, sequence=None,
                    received_at="2026-11-27T23:49:57Z", valid_until="2026-11-27T23:50:24Z")
    previous["receipts"] = [dict(status=200, received_at=previous["received_at"],
                                headers={"date": "Fri, 27 Nov 2026 23:49:54 GMT", "age": "3"})]
    later = dict(previous, received_at="2026-11-27T23:50:21Z", valid_until="2026-11-27T23:50:48Z")
    later["receipts"] = [dict(status=200, received_at=later["received_at"],
                             headers={"date": "Fri, 27 Nov 2026 23:50:18 GMT", "age": "3"})]
    assert revision(previous) == revision(later)
    assert adopt(previous, later) is previous
    assert adopt(previous, later, confirm_http=True) is later

    cached = deepcopy(later)
    cached["receipts"][0]["headers"]["age"] = "27"
    assert clock(cached) == clock(previous)
    assert adopt(previous, cached, confirm_http=True) is previous
    cached["received_at"] = cached["receipts"][0]["received_at"] = "2026-11-27T23:50:21.100Z"
    assert clock(cached) > clock(previous)
    assert adopt(previous, cached, confirm_http=True) is previous
    catalog = dict(previous["receipts"][0], path="/v3/public/catalog/markets")
    path = f"/v3/public/catalog/markets/{previous['market_id']}/book"
    prior_depth = dict(previous, sequence=10,
                       receipts=[catalog, dict(previous["receipts"][0], path=path, sequence=10)])
    renewed_depth = dict(later, sequence=10, valid_until=prior_depth["valid_until"],
                         receipts=[catalog, dict(later["receipts"][0], path=path, sequence=10)])
    assert clock(renewed_depth) == clock(prior_depth)
    assert dashboard_http_clock(renewed_depth) > dashboard_http_clock(prior_depth)
    assert adopt(prior_depth, renewed_depth, confirm_http=True) is renewed_depth
    assert adopt(prior_depth, renewed_depth, confirm_http=True, dashboard=True) is renewed_depth
    expires_at_receipt = dict(renewed_depth, identity_valid_until=renewed_depth["received_at"])
    assert adopt(prior_depth, expires_at_receipt, confirm_http=True) is prior_depth
    assert adopt(prior_depth, expires_at_receipt, confirm_http=True, dashboard=True) is expires_at_receipt
    assert adopt(prior_depth, dict(renewed_depth, receipts=[catalog]), confirm_http=True) is prior_depth
    source_time = dict(source_at=previous["received_at"])
    assert adopt(dict(previous, **source_time), dict(later, **source_time), confirm_http=True) == dict(previous, **source_time)


@pytest.mark.parametrize("venue,renews", [("kalshi", True), ("novig", False)])
def test_current_paper_cutoff_preserves_venue_specific_same_image_reuse(venue, renews):
    cutoff = stamp("2026-11-27T23:50:00Z")
    prior = dict(book(), venue=venue, source_at=None, received_at="2026-11-27T23:49:30Z",
                 valid_until=cutoff.isoformat(),
                 receipts=[dict(status=200, received_at="2026-11-27T23:49:30Z",
                                headers={"date": "Fri, 27 Nov 2026 23:49:30 GMT"})])
    later = dict(prior, received_at="2026-11-27T23:49:59Z",
                 valid_until="2026-11-27T23:50:29Z",
                 receipts=[dict(status=200, received_at="2026-11-27T23:49:59Z",
                                headers={"date": "Fri, 27 Nov 2026 23:49:59 GMT"})])
    assert revision(prior) == revision(later)
    assert _adopt_cutoff_book(prior, later, cutoff) is (later if renews else prior)
    assert _adopt_cutoff_book(prior, dict(later, received_at="2026-11-27T23:50:01Z"), cutoff) is prior
    cached = deepcopy(later)
    cached["receipts"][0]["headers"]["age"] = "29"
    assert _adopt_cutoff_book(prior, cached, cutoff) is prior


def test_paper_stream_gap_preserves_original_clocks_without_claiming_valid_depth():
    active = book()
    lost = '2026-11-27T23:49:58Z'
    gapped = dict(active, reason=STREAM_GAP, continuity_lost_at=lost, valid_until=lost,
                  book_confirmation={'confirmed_at': lost})
    retained = _retained_paper_book(gapped)
    for field in ('reason', 'source_at', 'received_at', 'continuity_lost_at', 'valid_until'):
        assert retained[field] == gapped[field]
    assert 'book_confirmation' not in retained
    assert _retained_paper_book(retained) == retained

    proven = dict(gapped, continuity_prior_valid_until=active['valid_until'])
    proven.pop('book_confirmation')
    retained = _retained_paper_book(proven)
    assert retained['reason'] is None
    assert retained['valid_until'] == active['valid_until']


def test_stream_gap_withdraws_only_the_matching_frame_and_requires_ordered_recovery():
    previous = dict(book(), venue="polymarket_us",
                    receipts=[dict(source=PMUS_STREAM, sha256="stream-body", subscription_id="subscription")])
    at = "2026-11-27T23:49:59Z"
    gap = dict(previous, reason=STREAM_GAP, levels=[], complete=False, valid_until=at,
               continuity_lost_at=at)
    assert adopt(None, gap) is None
    assert adopt(previous, gap) is gap
    assert adopt(gap, gap) is gap
    assert adopt(gap, previous) is gap
    same_clock = dict(previous, received_at="2026-11-27T23:50:00Z", receipts=[dict(status=200)])
    assert adopt(gap, same_clock) is gap
    newer_at = "2026-11-27T23:50:01Z"
    rest = dict(same_clock, source_at=newer_at, received_at=newer_at)
    assert adopt(gap, rest) is rest
    assert adopt(rest, gap) is rest


def test_venue_feed_activity_uses_successful_transport_receipts_and_never_local_rereads():
    at = stamp("2026-11-27T23:50:00Z")
    trader = NativeTrading(SimpleNamespace(), now=lambda: at)
    stream = (at - timedelta(seconds=2)).isoformat()
    successful = (at - timedelta(seconds=1)).isoformat()
    trader._note_feed_responses("polymarket_us", [
        dict(source=PMUS_STREAM, received_at=stream),
        dict(status=200, received_at=successful),
        dict(status=429, received_at=at.isoformat()),
        dict(status=200, received_at=stream),
    ])
    trader._note_feed_time("polymarket_us", "last_stream_gap_at", at)
    assert trader.progress["feed_activity"]["polymarket_us"] == dict(
        last_response_at=successful, last_stream_response_at=stream, last_stream_gap_at=at.isoformat())


def test_kalshi_identity_refresh_protects_priced_deadline_within_existing_turns():
    at = stamp("2026-11-27T23:50:00Z")
    trader = NativeTrading(SimpleNamespace(), now=lambda: at)

    def binding(minutes, seconds):
        start = at + timedelta(minutes=minutes)
        return dict(venue="kalshi", _record=dict(event=dict(competition="NBA", scheduled_start=start.isoformat())),
                    terms_valid_until=(at + timedelta(seconds=seconds)).isoformat())

    trader.bindings = {
        "unpriced": binding(20, 2),
        "priced": binding(30, 10),
        "most_urgent": binding(40, 2),
        "outside_lead": binding(50, 25),
    }
    trader.references = {"unpriced": at + timedelta(seconds=30)}
    trader.priced_expiries = {cid: at + timedelta(seconds=2) for cid in trader.bindings if cid != "unpriced"}
    urgent = ("NBA", at + timedelta(minutes=40))
    assert trader._identity_scope("kalshi", {}) == urgent
    assert trader._identity_scope("kalshi", {urgent: at}) == ("NBA", at + timedelta(minutes=30))


@pytest.mark.parametrize("venue", ("kalshi", "polymarket_us"))
def test_identity_refresh_rotates_due_distant_occurrences_after_near_work(venue):
    at = stamp("2026-11-27T23:50:00Z")
    trader = NativeTrading(SimpleNamespace(), now=lambda: at)
    starts = {
        "near": at + timedelta(hours=1),
        "nfl": at + timedelta(hours=21),
        "other": at + timedelta(hours=22),
        "beyond": at + timedelta(hours=25),
    }
    for key, start in starts.items():
        trader.bindings[key] = dict(
            venue=venue,
            reason=None,
            terms_valid_until=(at - timedelta(seconds=5)).isoformat(),
            _record=dict(
                event=dict(competition="NFL", scheduled_start=start.isoformat()),
                comparison_source_metadata=dict(alternate=key == "nfl"),
            ),
        )
    trader.references["nfl"] = at + timedelta(hours=20)
    trader.priced_expiries["near"] = at + timedelta(seconds=2)
    near, nfl, other = [("NFL", starts[key]) for key in ("near", "nfl", "other")]

    assert trader._identity_scope(venue, {}) == near
    attempts = {near: at}
    assert trader._identity_scope(venue, attempts) == nfl
    attempts[nfl] = at
    assert trader._identity_scope(venue, attempts) is None
    at += timedelta(seconds=30)
    # Even while an ordinary near scope is due again, the distant cohort
    # retains its previously budgeted turn.
    trader.priced_expiries.clear()
    assert trader._identity_scope(venue, attempts) == other
    trader.bindings["other"]["reason"] = "native_market_halted"
    assert trader._identity_scope(venue, attempts) == nfl


def test_native_revision_regression_and_sequence_conflict_cannot_replace_book():
    previous = book()
    changed = dict(previous, levels=[dict(price=".30", quantity="5000")])
    assert adopt(previous, changed) is previous
    assert adopt(previous, dict(changed, sequence=9)) is previous
    assert (
        adopt(previous, dict(changed, sequence=11, source_at="2026-11-27T23:49:55Z"))
        is previous
    )
    newer = dict(changed, sequence=11, source_at="2026-11-27T23:49:57Z")
    assert adopt(previous, newer) is newer
    # Persisted JSON has exactly the same ordering behavior after restart.
    assert adopt(deepcopy(previous), newer) is newer


def test_wrong_instrument_does_not_move_book_and_ordered_halt_is_authoritative():
    previous = book()
    assert adopt(previous, dict(previous, outcome_id="wrong-side")) is previous
    halt = dict(
        previous,
        reason="native_market_halted",
        sequence=11,
        source_at="2026-11-27T23:49:57Z",
    )
    assert adopt(previous, halt) is halt
    assert adopt(halt, dict(halt, received_at="2026-11-27T23:50:00Z")) is halt
    stale = dict(halt, source_at="2026-11-27T23:49:55Z")
    assert adopt(previous, stale) is previous
    assert adopt(previous, dict(halt, sequence=9)) is previous
    # A second transport with no comparable sequence cannot reopen a halted
    # book using the same venue timestamp.
    assert adopt(halt, dict(halt, reason=None, sequence=None)) is halt


def test_first_exact_book_replaces_unobserved_inventory():
    incoming = book()
    placeholder = dict(
        incoming,
        reason="book_unobserved",
        levels=[],
        source_at=None,
        received_at="2026-11-27T23:50:00Z",
        sequence=None,
    )
    assert adopt(placeholder, incoming) is incoming


def test_committed_synchronized_kalshi_delta_at_same_source_tick_changes_exact_depth():
    from app.comparison.native_observation import SYNCHRONIZED_STREAM, material_revision

    first = dict(book(), venue='kalshi', sequence=None,
                 receipts=[dict(source=SYNCHRONIZED_STREAM, book_id='initial', sequence='101')])
    later = '2026-11-27T23:50:00Z'
    delta = dict(first, received_at=later, levels=[dict(price='.25', quantity='75')],
                 receipts=[dict(source=SYNCHRONIZED_STREAM, book_id='book-after-delta', sequence='102')])
    assert adopt(first, delta, dashboard=True) is delta
    assert adopt(delta, first, dashboard=True) is delta
    assert material_revision(first) != material_revision(delta)
    gap = dict(delta, reason=STREAM_GAP, continuity_lost_at=later)
    assert material_revision(gap) == material_revision(delta)


@pytest.mark.parametrize("minutes,renew", [(120, False), (10, True)])
def test_polymarket_quiet_display_and_purchase_renewal_until_continuity_is_lost(minutes, renew):
    from email.utils import format_datetime

    from app.collection.native_trading_pmus_stream import DashboardMarketStream

    at = stamp("2026-11-27T23:50:00Z")
    now = [at]
    start = at + timedelta(minutes=minutes)
    binding = dict(book(), venue="polymarket_us", route="exact-slug", native_side="Long",
                   scheduled_start=start.isoformat(), terms_valid_until=start.isoformat(), reason=None,
                   sequence=None)
    plan = {"side": binding}
    frame = dict(marketSlug="exact-slug", transactTime=at.isoformat(), state="MARKET_STATE_OPEN",
                 bids=[], offers=[dict(px=dict(value="0.50", currency="USD"), qty="20"),
                                  dict(px=dict(value="0.52", currency="USD"), qty="12")])
    requests = []

    class REST:
        async def read_native(self, pending, _cutoff, *, batch, pace_polymarket, dashboard):
            assert batch and pace_polymarket and dashboard
            if pending:
                requests.append(set(pending))
            proof = dict(status=200, requested_at=now[0].isoformat(), received_at=now[0].isoformat(),
                         headers=dict(date=format_datetime(now[0], usegmt=True)))
            return {cid: dict(row, source_at=now[0].isoformat(), received_at=now[0].isoformat(),
                              sequence=None, receipts=[proof], levels=[dict(price="0.49", quantity="20")],
                              valid_until=(now[0]+timedelta(seconds=30)).isoformat())
                    for cid, row in pending.items()}

    async def run():
        trader = NativeTrading(None, now=lambda: now[0])
        trader.synchronized = lambda *_, **_options: {}
        stream = DashboardMarketStream(now=lambda: now[0], allowed=lambda: True)
        stream.task = asyncio.create_task(asyncio.Event().wait())
        try:
            stream._image(frame, b"original", at.isoformat(), subscription_id='first')
            observations = await trader.read_exchanges(REST(), stream, plan, plan, start)
            original = observations['side']
            stream.acknowledge(observations)
            assert original["levels"][0] == dict(price="1/2", quantity="20")
            assert requests == []
            now[0] += timedelta(seconds=60)
            stream._image(frame, b"repeated", at.isoformat(), subscription_id='first')
            # The replay did not renew either the frame or its execution
            # deadline. Outside the window there is no forced purchase GET.
            cutoff = now[0] + timedelta(seconds=6)
            renewed = await trader.read_exchanges(REST(), stream, plan, plan, cutoff)
            assert await stream.read(plan, cutoff) == observations
            assert stamp(original['valid_until']) == at + timedelta(seconds=30)
            assert not stream.checkpoint_books(plan, cutoff)
            if renew:
                assert requests == [{"side"}]
                current = renewed["side"]
                assert current["levels"] == [dict(price="0.49", quantity="20")]
                assert adopt(original, current, confirm_http=True, dashboard=True) is current
                assert adopt(current, original, dashboard=True) is current
            else:
                assert renewed == {} and requests == []
                current = original
            now[0] += timedelta(seconds=1)
            size = dict(frame, transactTime=now[0].isoformat(), offers=[
                dict(px=dict(value="0.50", currency="USD"), qty="0"), frame['offers'][1]])
            stream._image(size, b"remove-first", at.isoformat(), subscription_id='first')
            updated = (await trader.read_exchanges(REST(), stream, plan, plan, start))['side']
            assert updated['levels'] == [dict(price='13/25', quantity='12')]
            assert adopt(current, updated, dashboard=True) is updated
            now[0] += timedelta(seconds=1)
            closed = dict(size, transactTime=now[0].isoformat(), offers=[])
            stream._image(closed, b"empty", at.isoformat(), subscription_id='first')
            empty = (await trader.read_exchanges(REST(), stream, plan, plan, start))['side']
            assert empty['complete'] and empty['levels'] == []
            assert adopt(updated, empty, dashboard=True) is empty
            now[0] += timedelta(seconds=1)
            stream._lose_images()
            assert stream.pending_gaps == {'first'}
            rest = (await trader.read_exchanges(REST(), stream, plan, plan, start))['side']
            assert requests == [{"side"}] * (1 + renew)
            gap = dict(empty, reason=STREAM_GAP, continuity_lost_at=now[0].isoformat())
            assert adopt(empty, gap, dashboard=True) is gap
            assert adopt(gap, rest, dashboard=True) is gap
            now[0] += timedelta(seconds=1)
            later = (await trader.read_exchanges(REST(), stream, plan, plan, start))['side']
            assert adopt(gap, later, confirm_http=True, dashboard=True) is later
            stream._image(frame, b"old", now[0].isoformat(), subscription_id='next')
            assert not stream.images
            stream._image(dict(closed, offers=frame['offers']), b"conflict", now[0].isoformat(),
                          subscription_id='next')
            assert not stream.images
            requested = now[0].isoformat()
            now[0] += timedelta(seconds=1)
            stream._image(closed, b"new-snapshot-same-clock", requested, subscription_id='next')
            recovered = (await stream.read(plan, start, new_only=True))['side']
            assert adopt(gap, recovered, dashboard=True) is recovered
            assert recovered['source_at'] == empty['source_at']
        finally:
            await stream.close()

    asyncio.run(run())


def test_novig_reads_next_event_while_previous_event_write_waits(monkeypatch):
    at = stamp("2026-11-27T23:50:00Z")
    plan = {
        event: dict(venue="novig", event_id=event, market_id=event)
        for event in ("first", "second")
    }
    monkeypatch.setattr(
        "app.collection.native_trading.novig_bindings",
        lambda event, *_args, **_kwargs: {event["eventId"]: plan[event["eventId"]]},
    )
    monkeypatch.setattr(
        "app.collection.native_trading.book_depth",
        lambda *_args, **_kwargs: {"reason": "timeout"},
    )

    async def run():
        writer_started = asyncio.Event()
        release_writer = asyncio.Event()
        second_read = asyncio.Event()
        writes = []
        trader = NativeTrading(None, now=lambda: at)
        trader.enabled = lambda _venue=None: True
        trader.protected = lambda: False

        async def save(batch, *, wait_for_sgo_turn):
            assert not wait_for_sgo_turn
            writes.append(list(batch))
            if "first" in batch:
                writer_started.set()
                await release_writer.wait()

        class Novig:
            async def read_event_metadata(self, event, cutoff, *, lifecycle):
                if event == "second":
                    await writer_started.wait()
                    second_read.set()
                return {"eventId": event, "status": "OPEN_PREGAME"}, {}, None

            async def read_event(self, event, cutoff, *, moneyline):
                return SimpleNamespace(markets={}, reason=None)

            async def read_book(self, market, cutoff, *, on_dispatch):
                on_dispatch(at)
                return PublicBookDepth(None, None, "timeout")

        trader.save = save
        # Minimal normalized bindings for the catalog fallback.
        for binding in plan.values():
            binding["_binding"] = {}
        turn = asyncio.create_task(
            trader.read_novig(Novig(), plan, at + timedelta(seconds=6))
        )
        try:
            await asyncio.wait_for(second_read.wait(), timeout=2)
            assert writes == [["first"]]
        finally:
            release_writer.set()
            assert await turn
        assert writes == [["first"], ["second"]]

    asyncio.run(run())


def test_one_venue_turn_keeps_both_sides_and_does_not_advance_another_venue():
    at = stamp("2026-11-27T23:50:00Z")
    trader = NativeTrading(None, now=lambda: at)
    start = at + timedelta(hours=1)
    event = {"scheduled_start": start.isoformat(), "competition": "NBA"}
    for venue in ("kalshi", "polymarket_us"):
        for side in ("long", "short"):
            trader.bindings[f"{venue}-{side}"] = dict(
                venue=venue,
                event_id="event",
                market_id="market",
                route="market",
                scheduled_start=start.isoformat(),
                terms_valid_until=(at + timedelta(seconds=50)).isoformat(),
                reason=None,
                _record={"event": event},
            )
    trader.references["polymarket_us-long"] = at + timedelta(minutes=5)
    assert set(trader._book_plan("kalshi")[0]) == {"kalshi-long", "kalshi-short"}
    plan, streaming = trader._book_plan("polymarket_us")
    assert set(plan) == set(streaming) == {"polymarket_us-long", "polymarket_us-short"}
    assert trader._book_plan("kalshi")[0] == {}
    assert trader._identity_scope("polymarket_us", {}) is None
    # Only a serviced Polymarket book starts the refresh clock.
    key = ("polymarket_us", "event", "market")
    assert key not in trader.attempted
    trader.attempted[key] = at
    for side in ("long", "short"):
        trader.bindings[f"polymarket_us-{side}"]["terms_valid_until"] = at.isoformat()
    polled, subscribed = trader._book_plan("polymarket_us")
    assert not polled and set(subscribed) == {"polymarket_us-long", "polymarket_us-short"}
    assert trader._identity_scope("polymarket_us", {}) == ("NBA", start)
    assert trader._identity_scope("polymarket_us", {("NBA", start): at}) is None


def test_due_book_turn_prioritizes_usable_references_and_keeps_cold_cohorts():
    at = stamp("2026-11-27T23:50:00Z")
    trader = NativeTrading(None, now=lambda: at)
    for cohort, starts in (("hot", 1), ("near", 1), ("distant", 3)):
        for count in range(20):
            cid = f"{cohort}-{count:02}"
            trader.bindings[cid] = dict(
                venue="kalshi", event_id=cid, market_id=cid,
                terms_valid_until=(at + timedelta(minutes=1)).isoformat(),
                _record={"event": {"scheduled_start": (at + timedelta(hours=starts)).isoformat()}},
            )
            if cohort == "hot":
                trader.references[cid] = at + timedelta(minutes=1)
                trader.attempted[("kalshi", cid, cid)] = at - timedelta(seconds=4)
    plan, _ = trader._book_plan("kalshi")
    actual = {
        cohort: sum(cid.startswith(cohort) for cid in plan)
        for cohort in ("hot", "near", "distant")
    }
    assert actual == {"hot": 20, "near": 20, "distant": 12}


@pytest.mark.parametrize("venue,life", [("kalshi", 30), ("polymarket_us", 30), ("novig", 5)])
def test_book_turn_respects_venue_renewal_policy_without_a_reference(venue, life):
    from app.collection.native_trading import BOOKS_PER_TURN

    received = stamp("2026-11-27T23:50:00Z")
    expiry = received + timedelta(seconds=life)
    now = received + timedelta(seconds=1)
    trader = NativeTrading(None, now=lambda: now)
    start = received + timedelta(hours=1)
    capacity = BOOKS_PER_TURN[venue]
    for index in range(capacity + 2):
        market = f"market-{index}"
        trader.bindings[market] = dict(
            venue=venue, event_id=market, market_id=market, route=market,
            reason=None, scheduled_start=start.isoformat(), terms_valid_until=start.isoformat(),
            _record={"event": {"scheduled_start": start.isoformat()}},
        )
    priced = f"market-{capacity + 1}"
    trader.attempted[venue, priced, priced] = received
    trader.priced_expiries[priced] = expiry

    first_turn, _ = trader._book_plan(venue)
    assert priced not in first_turn
    if venue in ('novig', 'polymarket_us'):
        requested = {(venue, row['event_id'], row['market_id']): now for row in first_turn.values()}
        assert requested.keys().isdisjoint(trader.attempted)
        trader.attempted.update(requested)
    # The Novig receipt deadline belongs to execution. Without a reference
    # its ordinary refresh follows the existing cold book interval.
    now = expiry - timedelta(seconds=1)
    plan, _ = trader._book_plan(venue)
    assert len(plan) < capacity  # The first turn already covered cold markets.
    if venue == 'novig':
        assert priced not in plan
        from app.collection.native_trading import COLD_BOOK_INTERVAL
        now = received + COLD_BOOK_INTERVAL
        assert priced in trader._book_plan(venue)[0]
        trader.attempted[venue, priced, priced] = now
    else:
        assert priced in plan
        if venue == 'polymarket_us':
            trader.attempted[venue, priced, priced] = now
    assert priced not in trader._book_plan(venue)[0]


def test_novig_recent_price_does_not_displace_a_due_near_market():
    at = stamp("2026-11-27T23:50:00Z")
    trader = NativeTrading(None, now=lambda: at)
    for market, hours in (("renewal", 1), ("near", 1), ("hot", 1), ("distant", 3)):
        trader.bindings[market] = dict(
            venue="novig", event_id=market, market_id=market,
            _record={"event": {"scheduled_start": (at + timedelta(hours=hours)).isoformat()}},
        )
    trader.attempted["novig", "renewal", "renewal"] = at - timedelta(seconds=4)
    trader.priced_expiries["renewal"] = at + timedelta(seconds=1)
    trader.references["hot"] = at + timedelta(seconds=60)
    assert set(trader._book_plan("novig")[0]) == {"near", "hot", "distant"}


@pytest.mark.parametrize("minutes", [3, 30])
@pytest.mark.parametrize("alternate", [None, False])
def test_novig_main_slot_requires_source_confirmation_at_any_pregame_time(minutes, alternate):
    at = stamp("2026-12-09T02:27:00Z")
    trader = NativeTrading(None, now=lambda: at)
    event = {"scheduled_start": (at + timedelta(minutes=minutes)).isoformat()}
    for index in range(4):
        contract = f"alternate-{index}"
        trader.bindings[contract] = dict(venue="novig", event_id="game", market_id=contract,
            _record=dict(event=event, comparison_source_metadata=dict(alternate=True)))
        trader.references[contract] = at + timedelta(minutes=3)
        trader.attempted["novig", "game", contract] = at - timedelta(seconds=30)
    trader.bindings["main"] = dict(venue="novig", event_id="game", market_id="main",
        _record=dict(event=event, comparison_source_metadata=dict(alternate=alternate)))
    trader.references["main"] = at + timedelta(minutes=3)
    trader.reference_main_lines["main"] = True
    trader.attempted["novig", "game", "main"] = at - timedelta(seconds=4)

    plan, _ = trader._book_plan("novig")
    if alternate is False:
        assert list(plan) == ["main", "alternate-0", "alternate-1"]
    else:
        assert list(plan) == ["alternate-0", "alternate-1", "alternate-2"]


@pytest.mark.parametrize('seconds', [598, 1800])
def test_novig_due_main_and_first_observation_share_turn_across_checkpoint(seconds):
    at = stamp('2026-12-19T21:20:02Z')
    trader = NativeTrading(None, now=lambda: at)
    for market in ('renewal-a', 'renewal-b', 'renewal-c', 'unattempted'):
        trader.bindings[market] = dict(venue='novig', event_id=market, market_id=market,
            _record=dict(event=dict(scheduled_start=(at + timedelta(seconds=seconds)).isoformat()),
                         comparison_source_metadata=dict(alternate=False)))
        if market != 'unattempted':
            trader.attempted['novig', market, market] = at - timedelta(seconds=3)
            trader.priced_expiries[market] = at + timedelta(seconds=1)
            trader.references[market] = at + timedelta(minutes=5)
    planned, _ = trader._book_plan('novig')
    assert list(planned) == ['renewal-a', 'renewal-b', 'unattempted']


@pytest.mark.parametrize('oldest', ['near', 'distant'])
@pytest.mark.parametrize('minutes_to_start', [9, 30])
def test_novig_referenced_mains_share_the_turn_with_near_and_distant_books(oldest, minutes_to_start):
    at = stamp('2026-12-09T15:50:00Z')
    trader = NativeTrading(None, now=lambda: at)
    for market, minutes in (('main-one', minutes_to_start), ('main-two', minutes_to_start), ('near', 60), ('distant', 180)):
        main = market.startswith('main-')
        trader.bindings[market] = dict(
            venue='novig', event_id=market, market_id=market,
            _record=dict(event=dict(scheduled_start=(at + timedelta(minutes=minutes)).isoformat()),
                         comparison_source_metadata=dict(alternate=not main)),
        )
        if main:
            trader.references[market] = at + timedelta(minutes=9)
        if market in ('near', 'distant') and market != oldest:
            trader.attempted['novig', market, market] = at - timedelta(seconds=31)

    plan, _ = trader._book_plan('novig')
    assert list(plan) == ['main-one', 'near', 'distant']
    # After the first main is attempted, the other takes its place next turn.
    trader.attempted['novig', 'main-one', 'main-one'] = at
    assert list(trader._book_plan('novig')[0]) == ['main-two', 'near', 'distant']


def test_novig_turn_keeps_capacity_for_one_due_source_main_market():
    at = stamp("2026-11-29T06:00:58Z")
    trader = NativeTrading(None, now=lambda: at)
    event = {"scheduled_start": "2026-11-29T17:00:00Z"}
    for market in ("a-unknown", "b-alternate", "c-alternate", "main", "newer-main"):
        for side in ("home", "away"):
            alternate = None if market == "a-unknown" else not market.endswith("main")
            trader.bindings[f"{market}-{side}"] = dict(
                venue="novig",
                event_id="same-game",
                market_id=market,
                _record=dict(
                    event=event, comparison_source_metadata=dict(alternate=alternate)
                ),
            )
    trader.attempted["novig", "same-game", "main"] = at - timedelta(seconds=31)
    trader.attempted["novig", "same-game", "newer-main"] = at - timedelta(seconds=29)

    plan, _ = trader._book_plan("novig")
    assert list(dict.fromkeys(item["market_id"] for item in plan.values())) == [
        "main",
        "a-unknown",
        "b-alternate",
    ]
    assert set(plan) == {
        f"{market}-{side}"
        for market in ("main", "a-unknown", "b-alternate")
        for side in ("home", "away")
    }


def test_cache_clock_is_independent_of_receive_time_and_age():
    previous = book()
    previous.pop("source_at")
    previous["receipts"] = [
        dict(
            received_at="2026-11-27T23:49:58Z",
            headers={"date": "Fri, 27 Nov 2026 23:49:55 GMT", "age": "2"},
        )
    ]
    incoming = deepcopy(previous)
    incoming["receipts"][0]["received_at"] = "2026-11-27T23:50:00Z"
    incoming["receipts"][0]["headers"]["age"] = "4"
    assert clock(previous) == clock(incoming)
    assert adopt(previous, incoming) is previous


@pytest.mark.parametrize("venue", ["kalshi", "polymarket_us"])
def test_open_terms_have_time_to_retry_before_the_next_book_expires(venue):
    at = stamp("2026-11-27T23:50:00Z")
    trader = NativeTrading(None, now=lambda: at)
    for key, minutes in (("live", 30), ("upcoming", 75)):
        start = at + timedelta(minutes=minutes)
        trader.bindings[key] = dict(venue=venue,
            _record=dict(event=dict(competition="NBA", scheduled_start=start.isoformat())),
            terms_valid_until=(at + timedelta(seconds=27)).isoformat())
        trader.priced_expiries[key] = at + timedelta(seconds=5)
    scope = ("NBA", at + timedelta(minutes=30))
    assert trader._identity_scope(venue, {}) == scope
    assert trader._identity_scope(venue, {scope: at}) is None
