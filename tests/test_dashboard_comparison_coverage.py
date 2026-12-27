"""Coverage counts exchange sides before grouping, ordering and pagination."""

from datetime import datetime, timedelta, timezone

from app.dashboard.dashboard_snapshot import DashboardSnapshot, DEFAULT_VIEW

AT = datetime(2026, 12, 24, 17, 26, tzinfo=timezone.utc)


def side(name, reason=None, *, price=".4", size="100", ev=None, **extra):
    kickoff = (AT + timedelta(hours=23)).isoformat()
    return dict(
        id=name,
        venue="kalshi",
        league="NBA",
        kickoff=kickoff,
        family="total",
        book_status="fresh",
        posted=dict(native_price_probability=price),
        eligibility_reason=reason,
        upcoming_unranked=bool(reason),
        calculation=dict(net_ev_ratio=ev, reason=reason),
        liquidity=dict(best_level_purchase_usd=size),
        display=dict(fair_odds="+150" if ev else None),
        **extra,
    )


def board(rows):
    return DashboardSnapshot(dict(read_at=AT.isoformat(), rows=rows))


def test_coverage_precedes_grouping_and_paging_and_counts_each_exclusion_once():
    first = side("a", ev="0", other_quotes=[side("b", ev="0.02")])
    first["other_quotes"][0]["venue"] = "polymarket_us"
    snapshot = board([
        first,
        side("empty", "confirmed_empty", price=None),
        side("thin", "below_minimum_size", ev=".04", size=".99"),
        side("both", "below_minimum_size", price=".01", size="3"),
        side("one", "reference_two_trusted_books_required"),
        side("terms", "depth_equality_probability_unverified"),
        side("publication", "native_reference_publication_pending"),
        side("unexplained", "unrecognized_reason"),
    ])
    for view in ("upcoming", "ranked"):
        packet = snapshot.select(None, None, None, **dict(DEFAULT_VIEW, view=view, limit=1, filter_odds=True))
        coverage = packet["valuation_coverage"]
        assert packet["stored_offers"] == 9
        assert packet["live_total"] == 1
        assert coverage["priced"] == 8
        assert coverage["priced_with_ev"] == 3
        assert coverage["in_odds_range"] == 7
        assert coverage["at_price_minimum"] == 6
        assert coverage["modeled"] == 2
        assert coverage["rank_exclusions"] == dict(
            no_price=1, price=1, quantity=1, trusted_books=1, terms=1, processing=1, unknown=1,
        )
        assert sum(coverage["rank_exclusions"].values()) + coverage["modeled"] == packet["stored_offers"]
    scoped = snapshot.select("NBA", "total", "polymarket_us", **DEFAULT_VIEW)
    assert scoped["valuation_coverage"]["rank_exclusions"] == {}
    assert scoped["valuation_coverage"]["modeled"] == 1


def test_same_sides_reconcile_as_new_exact_pairs_arrive():
    for modeled, single, empty in [(14, 0, 240), (194, 58, 2), (254, 0, 0)]:
        rows = [
            side(str(i), ev="-.004") if i < modeled else
            side(str(i), "reference_two_trusted_books_required") if i < modeled + single else
            side(str(i), "reference_exact_pair_unavailable", reference_gap="line")
            for i in range(254)
        ]
        packet = board(rows).select(None, None, None, **dict(DEFAULT_VIEW, limit=20))
        coverage = packet["valuation_coverage"]
        assert coverage["priced"] == 254
        assert coverage["priced_with_ev"] == coverage["modeled"] == modeled
        assert coverage["rank_exclusions"] == {
            label: total for label, total in [("trusted_books", single), ("line", empty)] if total
        }


def test_ask_priority_changes_on_the_same_snapshot_across_blocks():
    snapshot = board([side(f"empty-{i:03}", price=None) for i in range(130)] + [side("priced")])
    for priority, expected in [(False, "empty-000"), (True, "priced"), (False, "empty-000")]:
        page = snapshot.select(None, None, None, current_book_first=priority, **dict(DEFAULT_VIEW, limit=1))
        assert (page["total"], page["live_total"]) == (131, 0)
        assert page["rows"][0]["id"] == expected
        assert page["valuation_coverage"]["rank_exclusions"] == {"no_price": 130, "unknown": 1}


def test_snapshot_requires_exact_ask_size_for_rank_and_arrivals():
    snapshot = board([
        side('unknown', ev='.04', size=None),
        side('rounds_up', ev='.04', size='399/400'),
        side('boundary', ev='.04', size='1', saved_price={'revision': 'old'}),
        side('above', ev='.04', size='1.01'),
    ])
    for view in ('upcoming', 'ranked'):
        packet = snapshot.select(None, None, None, **dict(DEFAULT_VIEW, view=view))
        assert packet['live_total'] == packet['valuation_coverage']['at_price_minimum'] == 2
        assert packet['valuation_coverage']['rank_exclusions'] == dict(quantity=1, size_unknown=1)
        arrivals = packet['positive_offers']
        assert {r['id'] for r in arrivals} == {'boundary', 'above'}
        assert all('liquidity' in r and 'dashboard_depth' not in r and 'saved_price' not in r for r in arrivals)
        assert {r['id'] for r in packet['rows'] if 'dashboard_depth' in r} == {'boundary', 'above'}


def test_novig_arrivals_preserve_the_current_depth_witness():
    witness = dict(revision='committed', observed_quantity='16000')
    quote = side('novig-book', ev='.04', revision='committed', size='56', saved_price=witness)
    quote['venue'] = 'novig'
    packet = board([quote]).select(None, None, None, **DEFAULT_VIEW)
    assert packet['positive_offers'][0]['saved_price'] == packet['rows'][0]['saved_price'] == witness
