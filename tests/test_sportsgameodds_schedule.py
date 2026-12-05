from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from app.collection.sportsgameodds_schedule import (
    PREGAME_TARGET, EventDue, available_objects, budgeted_policy, daily_allowance, daily_retry_at,
    discovery_interval, due_events, expected_account_reset, operating_day_start, ordinary_object_plan, projected_refresh_objects,
    response_object_charge,
)

NOW = datetime(2026, 11, 10, 20, tzinfo=timezone.utc)


def test_account_planning_reserves_and_unconfirmed_cutover():
    at = datetime(2026, 12, 5, 18, tzinfo=timezone.utc)
    state = dict(limit=100000, reserve=5000, held=0, charged=0, initial_used=82914,
                 interrupted=155, available=11931, reset_at=None)
    plan = ordinary_object_plan(state, day_objects=3680, at=at, expected_reset_day=12, protected=1)
    assert plan['account_target'] == 95000
    assert plan['hard_headroom'] == plan['planning_headroom'] == 11931
    assert plan['available'] == 0
    assert plan['daily_allowance'] == 2230
    assert plan['reason'] == 'sgo_ordinary_daily_planning_limit'
    assert plan['reset_basis'] == 'owner_expected'
    assert plan['expected_reset_at'] == '2026-12-12T00:00:00-05:00'
    paced = ordinary_object_plan(state, day_objects=184, at=at, expected_reset_day=12, protected=1)
    assert paced['daily_allowance'] == 1730
    assert paced['available'] == 1545
    assert paced['reason'] is None
    assert operating_day_start(at).isoformat() == '2026-12-05T00:00:00-05:00'
    later = expected_account_reset(at, 12) + timedelta(hours=1)
    unconfirmed = ordinary_object_plan(state, day_objects=0, at=later, expected_reset_day=12)
    assert unconfirmed['planning_headroom'] == 11931
    assert unconfirmed['available'] == 384
    assert expected_account_reset(later, 12).isoformat() == '2027-01-12T00:00:00-05:00'
    new_window = dict(state, initial_used=0, available=94845)
    plan = ordinary_object_plan(new_window, day_objects=100, at=later, expected_reset_day=12, protected=3)
    assert plan['daily_allowance'] == 3062
    assert plan['available'] == 2959


def test_due_priority_dedup_and_controls():
    events = [EventDue('distant', NOW + timedelta(days=5)),
              EventDue('near', NOW + timedelta(days=2)),
              EventDue('soon', NOW + timedelta(hours=1)),
              EventDue('live', NOW - timedelta(hours=1), live=True),
              EventDue('fresh', NOW + timedelta(hours=1), NOW - timedelta(minutes=29))]
    assert [e.event_id for e in due_events(events, NOW)] == ['live', 'soon', 'near', 'distant']
    assert due_events(events, NOW, stopped=True) == []
    assert due_events(events, NOW, paused=True) == []
    with pytest.raises(ValueError):
        due_events(events + [events[0]], NOW)


def test_source_timing_not_replaced_and_bad_clocks_fail_closed():
    event = EventDue('x', NOW + timedelta(hours=1), NOW + timedelta(seconds=1))
    with pytest.raises(ValueError):
        due_events([event], NOW)
    with pytest.raises(ValueError):
        due_events([EventDue('x', datetime(2026, 11, 10))], NOW)


def test_near_term_slate_refreshes_more_frequently_than_distant_games():
    events = [EventDue('tonight', NOW + timedelta(hours=10), NOW - timedelta(hours=1)),
              EventDue('later', NOW + timedelta(hours=30), NOW - timedelta(hours=1))]
    assert [e.event_id for e in due_events(events, NOW)] == ['tonight']


def test_approaching_games_are_prioritized_and_costed():
    events = [EventDue('approaching', NOW + timedelta(minutes=15), NOW - timedelta(minutes=2)),
              EventDue('later', NOW + timedelta(hours=6), NOW - timedelta(hours=1))]
    policy, projected = budgeted_policy(events, NOW, 1000)
    assert [e.event_id for e in due_events(events, NOW, policy=policy)] == ['approaching', 'later']
    assert policy.approaching == timedelta(minutes=1)
    assert policy.imminent == timedelta(hours=1)
    assert policy.approaching_window == timedelta(minutes=30)
    assert policy.imminent_window == timedelta(hours=24)
    # Fifteen minute polls, then 5.5 hourly objects + 30 late polls, and kickoff.
    assert projected == 53


def test_object_charge_reserve_and_unknown_exposure():
    assert response_object_charge(0) == 1
    assert response_object_charge(7) == 7
    assert available_objects(limit=2500, used=11, held=50, reserve=200) == 2239
    assert available_objects(limit=10, used=9, held=3, reserve=1) == 0
    for bad in (-1, True, 1.5):
        with pytest.raises(ValueError):
            response_object_charge(bad)


def test_pacing_requires_known_future_reset():
    assert daily_allowance(available=2300, now=NOW, reset_at=NOW + timedelta(days=23)) == 100
    assert daily_allowance(available=23, now=NOW, reset_at=NOW + timedelta(hours=2)) == 23
    with pytest.raises(ValueError):
        daily_allowance(available=100, now=NOW, reset_at=NOW)


def test_daily_retry_uses_guard_when_time_to_reset_shrinks_or_old_charges_age_out():
    reset = NOW+timedelta(days=2, seconds=1)
    assert daily_retry_at(available=19, requested=9, now=NOW, reset_at=reset,
                          expirations=[(NOW+timedelta(hours=12), 1)]) == NOW+timedelta(seconds=1)

    reset = NOW+timedelta(days=2)
    expiring = [(NOW+timedelta(seconds=12), 2), (NOW+timedelta(hours=12), 78)]
    assert daily_retry_at(available=80, requested=1, now=NOW, reset_at=reset,
                          expirations=expiring) == NOW+timedelta(seconds=12)
    assert daily_retry_at(available=1, requested=2, now=NOW, reset_at=reset, expirations=[]) == reset


def test_busy_slate_spends_headroom_on_near_start_prices_before_distant_polls():
    events = ([EventDue(f'i{i}', NOW + timedelta(hours=6)) for i in range(63)] +
              [EventDue(f'n{i}', NOW + timedelta(hours=24)) for i in range(182)] +
              [EventDue(f'd{i}', NOW + timedelta(days=5)) for i in range(267)])
    policy, projected = budgeted_policy(events, NOW, 4500)
    assert policy.near == timedelta(hours=24)
    assert policy.distant == timedelta(hours=96)
    assert timedelta(minutes=1) <= policy.approaching < policy.imminent
    assert projected <= 4500 * .9
    assert policy.imminent >= timedelta(hours=1)


def test_projection_follows_bands_and_stops_pregame_at_kickoff():
    policy = replace(PREGAME_TARGET, approaching=timedelta(minutes=3), imminent=timedelta(minutes=6),
                     approaching_window=timedelta(hours=2), imminent_window=timedelta(hours=12),
                     live=timedelta(minutes=15))
    soon = EventDue('soon', NOW+timedelta(hours=1))
    later = EventDue('later', NOW+timedelta(hours=6))
    assert projected_refresh_objects([soon], NOW, policy, include_kickoff=False) == 20
    assert projected_refresh_objects([later], NOW, policy, include_kickoff=False) == 80
    assert projected_refresh_objects([EventDue('started',NOW)], NOW, policy,
                                     include_kickoff=False) == 0
    # Live is conservatively budgeted all day; no finish time is invented.
    assert projected_refresh_objects([EventDue('live',NOW,live=True)], NOW, policy) == 96


def test_first_post_start_poll_prioritizes_transition_and_does_not_retry_immediately():
    kickoff = EventDue('kickoff', NOW, NOW - timedelta(minutes=1))
    live = EventDue('live', NOW - timedelta(hours=1), NOW - timedelta(minutes=15), live=True)
    pregame = EventDue('pregame', NOW + timedelta(hours=1), NOW - PREGAME_TARGET.imminent - timedelta(minutes=1))
    assert [e.event_id for e in due_events([pregame, kickoff, live], NOW)] == ['live', 'kickoff', 'pregame']
    assert due_events([EventDue('kickoff', NOW, NOW)], NOW + timedelta(seconds=1)) == []


def test_due_kickoffs_use_the_poll_deadline_within_the_urgent_tier():
    # A stretched cadence clamps both first post-start deadlines to kickoff,
    # so an older source receipt must not outrank the earlier kickoff deadline.
    policy = replace(PREGAME_TARGET, approaching=timedelta(minutes=30))
    early = EventDue('early', NOW - timedelta(minutes=10), NOW - timedelta(minutes=12))
    late = EventDue('late', NOW - timedelta(minutes=1), NOW - timedelta(minutes=20))
    assert due_events([late, early], NOW, policy=policy) == [early, late]


def test_small_budget_slows_polling_instead_of_projecting_an_unaffordable_rate():
    events = [EventDue('live', NOW, live=True)]
    policy, projected = budgeted_policy(events, NOW, 10)
    assert policy.live > timedelta(minutes=15)
    assert projected <= 10 * .9


def test_refresh_floor_and_headroom_adapt_without_exceeding_shared_budget():
    events = [EventDue('live', NOW, live=True)]
    fast, fast_cost = budgeted_policy(events, NOW, 1000)
    medium, medium_cost = budgeted_policy(events, NOW, 500)
    slow, slow_cost = budgeted_policy(events, NOW, 150)
    assert fast.live == timedelta(minutes=3)
    assert fast.live < medium.live < slow.live
    for cost, budget in ((fast_cost,1000),(medium_cost,500),(slow_cost,150)):
        assert cost <= budget * .9
    amateur, _ = budgeted_policy(events, NOW, 10000,minimum_refresh=timedelta(minutes=10))
    assert amateur.live == timedelta(minutes=10)
    with pytest.raises(ValueError):
        budgeted_policy(events,NOW,1000,minimum_refresh=timedelta(0))


def test_pregame_only_budget_does_not_reserve_a_kickoff_poll():
    events = [EventDue('pregame', NOW + timedelta(hours=1))]
    policy, live_cost = budgeted_policy(events, NOW, 1000)
    pregame, pregame_cost = budgeted_policy(events, NOW, 1000, include_kickoff=False)
    assert pregame == policy and pregame_cost == live_cost - 1


def test_discovery_budget_adapts_to_retained_slate():
    assert discovery_interval(retained_events=512, daily_budget=4687) == timedelta(hours=12)
    assert discovery_interval(retained_events=991, daily_budget=4687) == timedelta(hours=24)
    assert discovery_interval(retained_events=985, daily_budget=4731,
                              projected_refresh_objects=3200) == timedelta(hours=24)
    assert discovery_interval(retained_events=985, daily_budget=4731,
                              projected_refresh_objects=3830) == timedelta(hours=72)


def test_combined_projection_protects_headroom_on_crowded_slate():
    tiers = [(25, -1), (19, 1), (41, 6), (265, 48), (635, 144)]
    events = [EventDue(f'{hours}:{i}', NOW + timedelta(hours=hours), live=hours < 0)
              for count, hours in tiers for i in range(count)]
    policy, refresh = budgeted_policy(events, NOW, 4736, discovery_walk_objects=985)
    discovery = discovery_interval(retained_events=985, daily_budget=4736, projected_refresh_objects=refresh)
    assert policy.live >= timedelta(minutes=3)
    assert policy.distant >= timedelta(hours=48)
    assert refresh + 985 * timedelta(days=1) / discovery <= 4736 * .9


def test_captured_busy_pregame_shape_improves_forty_five_minutes_within_allowance():
    # Six-league server shape: game day, tomorrow, then a large cold catalog.
    events = ([EventDue(f'today{i}',NOW+timedelta(hours=6),NOW) for i in range(76)] +
              [EventDue(f'tomorrow{i}',NOW+timedelta(hours=30),NOW) for i in range(45)] +
              [EventDue(f'near{i}',NOW+timedelta(hours=60),NOW) for i in range(160)] +
              [EventDue(f'cold{i}',NOW+timedelta(days=10),NOW) for i in range(564)])
    policy, refresh = budgeted_policy(events,NOW,5891,discovery_walk_objects=850,include_kickoff=False)
    discovery=discovery_interval(retained_events=850,daily_budget=5891,projected_refresh_objects=refresh)
    assert policy.approaching == timedelta(minutes=1)
    assert policy.imminent == timedelta(hours=1)
    assert refresh+850*timedelta(days=1)/discovery <= 5891*.9


def test_hourly_to_minute_transition_is_exact():
    policy,_=budgeted_policy([],NOW,10000,include_kickoff=False)
    last=NOW-timedelta(minutes=2)
    outside=EventDue('early',NOW+timedelta(minutes=30,seconds=1),last)
    inside=EventDue('late',NOW+timedelta(minutes=30),last)
    assert due_events([outside,inside],NOW,policy=policy) == [inside]
    assert policy.imminent == timedelta(hours=1)
