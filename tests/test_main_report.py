"""Frozen purchase cohorts and simultaneous exposure use exact cashflows."""

import json

import pytest
from datetime import datetime, timedelta, timezone
from fractions import Fraction as F

from app.research import main_report

NOW = datetime(2026, 11, 20, 3, tzinfo=timezone.utc)


def fill(start=0, end=None, stake="10", result="pending"):
    return dict(
        paper_finished_at=(NOW + timedelta(minutes=start)).isoformat(),
        kickoff=(NOW + timedelta(minutes=45)).isoformat(),
        grade_observed_at=(NOW + timedelta(minutes=end)).isoformat()
        if end is not None
        else None,
        grade_state=result,
        execution_modeled_stake_usd=stake,
        execution_modeled_win_profit_usd="5",
        grade_staked_usd=stake,
        grade_expected_usd="1/2",
        grade_pnl_usd="5",
        missing_terms=False,
        venue="kalshi",
        sportsbook_line_role="main",
    )


def test_open_unresolved_peak_overlap_and_simultaneous_release():
    rows = [
        fill(5, stake="8", result="unresolved"),
        fill(1, 5, stake="9.99", result="push"),
        fill(2, 6, result="win"),
        fill(6, stake="7"),
    ]
    amounts = main_report.exposure(rows)
    assert F(amounts["active_usd"]) == 15
    assert F(amounts["peak_usd"]) == F("19.99")
    assert amounts["peak_at"] == rows[2]["paper_finished_at"]


def test_unknown_release_or_terms_does_not_imply_zero_risk():
    missing = main_report.exposure([fill(result="void"), fill(stake="8")])
    assert missing == dict(active_usd="8", peak_usd=None, peak_at=None)
    bad_terms = main_report.exposure([dict(fill(), missing_terms=True)])
    assert bad_terms == dict(active_usd=None, peak_usd=None, peak_at=None)


def test_groups_include_active_but_compare_only_wins_and_losses():
    rows = [fill(), fill(2, 10, result="win"), fill(3, 11, result="push")]
    groups = main_report.grouped(rows)
    matched = dict(fills=3, compared=1, stake="10", expected="1/2", actual="5")
    assert groups["day"] == {"2026-11-19": matched}
    assert groups["role"] == {"main": matched}
    assert groups["odds"] == {"−200 to below even": matched}
    assert groups["timing"] == {"30–60 min": matched}
    assert (
        main_report.timing(
            dict(fill(), sportsbook_start=(NOW + timedelta(minutes=15)).isoformat())
        )
        == "5–15 min"
    )
    assert main_report.timing(fill(40)) == "Outside window"


def test_weekly_nearest_before_even_distance_and_ev_independent_of_order():
    from scripts.weekly_paper import _replay_choice

    near = dict(
        id="first",
        role="alternate",
        family="total",
        anchor="7",
        distance="1",
        ev="0.04",
        probability="0.52",
    )
    far = dict(near, id="second", distance="2", ev="0.09", probability="0.50")
    spread = dict(near, id="third", family="spread", probability="0.49", ev="0.035")
    assert _replay_choice([far, near]) == (near, "nearest_then_even")
    assert _replay_choice([near, spread, far]) == (spread, "nearest_then_even")
    assert _replay_choice([far, spread, near]) == (spread, "nearest_then_even")
    tied = dict(spread, id="fourth", probability="0.51", ev="0.05")
    assert _replay_choice([spread, tied, near]) == (tied, "nearest_then_even")


@pytest.mark.parametrize(
    ("field", "wrong"),
    [
        ("line", "200"),
        ("effective_odds", "+400"),
        ("expected", "48"),
        ("risk", "1"),
        ("id", "x"),
    ],
)
def test_weekly_rejects_mutated_losing_candidate(field, wrong):
    from scripts.weekly_paper import _decision
    from tests.test_main_risk import contender

    first, a = contender(1, "main", ".52")
    second, b = contender(2, "alternate", ".5325")
    decision = dict(
        winner=a["id"],
        candidates=[a, b],
        cutoff=first["detected_at"],
        reason="highest_main_ev",
    )
    first.update(main_decision=json.dumps(decision))
    assert _decision(first, [first, second]) == decision
    b[field] = wrong
    first.update(main_decision=json.dumps(decision))
    with pytest.raises(ValueError, match="inconsistent main-first"):
        _decision(first, [first, second])


def test_weekly_market_comparison_requires_role_proof_at_selection():
    from scripts.weekly_paper import _decision
    from tests.test_main_risk import contender

    main, a = contender(1, "main", ".52")
    alternate, b = contender(2, "alternate", ".5325")
    alternate.update(disposition="inconclusive", sportsbook_status="confirmed", sportsbook_timely="True")
    b.update(reason="timeout")
    choice = dict(winner=a["id"], candidates=[a, b], cutoff=main["detected_at"], reason="highest_main_ev")
    main.update(main_decision=json.dumps(choice))
    assert _decision(main, [main, alternate]) == choice  # Legacy role was frozen at detection.
    with pytest.raises(ValueError, match="decision"):
        _decision(main, [main, alternate], markets=True)
    b.update(alternate_confirmed=True)
    main.update(main_decision=json.dumps(choice))
    assert _decision(main, [main, alternate], markets=True) == choice
    with pytest.raises(ValueError, match="decision"):
        _decision(main, [main, dict(alternate, sportsbook_timely="False")], markets=True)
    # A receipt attached after the decision cannot resolve a missing role retrospectively.
    b.update(alternate_confirmed=False)
    choice.update(reason="comparison_incomplete", winner=None)
    main.update(main_decision=json.dumps(choice), paper_status="abstained")
    assert _decision(main, [main, alternate], markets=True) == choice


def test_weekly_market_expiry_requires_abstention_and_elapsed_deadline():
    from scripts.weekly_paper import _decision
    from tests.test_main_risk import contender

    main, candidate = contender(1, "main", ".52")
    choice = dict(winner=None, candidates=[candidate], cutoff=main["detected_at"],
                  reason="comparison_expired", valid_until=NOW.isoformat())
    main.update(main_decision=json.dumps(choice), paper_status="abstained",
                paper_finished_at=NOW.isoformat(), paper_reason="comparison_expired")
    assert _decision(main, [main], markets=True) == choice
    with pytest.raises(ValueError, match="decision"):
        _decision(main, [main])
    for bad in (dict(main, paper_status="filled"),
                dict(main, paper_finished_at=(NOW - timedelta(microseconds=1)).isoformat())):
        with pytest.raises(ValueError, match="expiry"):
            _decision(bad, [bad], markets=True)


def test_all_positive_coverage_includes_blocked_and_requires_both_sends_on_the_stronger_revision():
    from app.research import market_opportunities as report

    def revision(i, **overrides):
        value = dict(
            id=str(i),
            opportunity_id=str(i),
            run_id="run",
            game="game",
            name="Home at Away",
            offer_id=str(i),
            selection_key=str(i),
            observed_at=NOW.isoformat(),
            close_reason=None,
            venue="kalshi",
            family="total",
            side="under",
            line=str(i),
            selection_label="Under",
            status="verification_capacity",
            purchase_range=False,
        )
        return dict(value, **overrides)

    def check(revision, **overrides):
        row = dict(
            id=revision,
            market_revision_id=revision,
            exchange_sent_at=NOW.isoformat(),
            sportsbook_requested_at=NOW.isoformat(),
            disposition="inconclusive",
            sportsbook_credits=1,
            sportsbook_request_id="shared",
            episode="group",
            reason="timeout",
            main_decision=None,
            paper_status="contender",
        )
        return report.attempt(dict(row, **overrides))

    # The only two-leg check was on revision 1. The subsequent stronger
    # revision didn't get past the sportsbook guard. No attempt or receipt
    # on either revision can cover the other.
    rows = [revision(i) for i in range(1, 21)]
    rows.append(revision(21, opportunity_id="1", offer_id="1", purchase_range=True))
    attempts = [
        check("1"),
        check(
            "21",
            sportsbook_requested_at=None,
            sportsbook_request_id=None,
            sportsbook_reason="sgo_ordinary_busy",
        ),
    ]
    result = report.summarize(rows, attempts, [])
    assert result["counts"]["revisions"] == 21
    assert result["metrics"] == {
        "discovery_completeness": dict(numerator=None, denominator=None),
        "verification_coverage": dict(numerator=1, denominator=20),
        "purchase_range_verification_coverage": dict(numerator=0, denominator=1),
        "verification_conclusiveness": dict(numerator=0, denominator=1),
        "execution_success": dict(numerator=0, denominator=0),
    }
    assert result["rows"][0]["reason"] == "sgo_ordinary_busy"
    assert result["counts"]["blocked"] == 20
    assert result["uncovered_reasons"] == {"verification_capacity": 19}
    assert {s["dimension"] for s in result["splits"]} == {"game", "venue"}
    assert all(
        s["purchase_range"] == 1 and s["range_covered"] == 0 for s in result["splits"]
    )
    assert result["attempt_outcomes"] == {"inconclusive": 1, "blocked": 1}

    assert result["range_uncovered_reasons"] == {"sgo_ordinary_busy": 1}
    # A later weak revision must neither displace nor explain the earlier gap.
    rows.append(revision(22, opportunity_id="1", status="stopped"))
    eligible = report.summarize(rows, attempts, [], eligible_only=True, size=1)
    strong, = eligible["rows"]
    assert [r["id"] for r in strong["revisions"]] == ["21"]
    assert not eligible["has_next"] and eligible["counts"]["opportunities"] == 1
    assert strong["reason"] == "sgo_ordinary_busy" and not strong["covered"]
    assert not report.summarize(rows, attempts, [], eligible_only=True, filters={"checked": "both"})["rows"]
    filtered = report.summarize(rows, attempts, [], filters={"gap": "range", "venue": "kalshi"})
    item, = filtered["rows"]
    assert item["outcome"] == "stopped" and item["range_gap_missing"] == "sportsbook"
    assert item["range_gap_revision_id"] == item["range_gap_attempt_id"] == "21"
    assert all(s["range_uncovered_reasons"] == {"sgo_ordinary_busy": 1} for s in filtered["splits"])
    for state in ("pending", "stopped", "interrupted", "inconclusive"):
        partial = check("21", id="other", exchange_sent_at=None, sent_at=None, exchange_reason=None,
                        sportsbook_reason="confirmed", disposition=state, reason=None)
        report_row = report.summarize(rows, [*attempts, partial], [])
        assert report_row["counts"]["range_covered"] == 0
        assert report_row["range_uncovered_reasons"] == {state if state!="inconclusive" else "unknown": 1}
        assert report_row["rows"][0]["range_gap_missing"] == "exchange"
    for state in ("queued", "superseded", "stopped", "verification_capacity"):
        changes = rows+[revision(23, opportunity_id="1", status=state, purchase_range=True)]
        gap = report.summarize(changes, attempts, [])
        assert gap["range_uncovered_reasons"] == {state: 1}
        assert gap["rows"][0]["range_gap_attempt_id"] is None
    late = check("21", id="late", disposition="late", reason="sportsbook_late")
    recovered = report.summarize(rows, [*attempts, late], [])
    assert recovered["range_uncovered_reasons"] == {}
    assert recovered["counts"]["range_covered"] == 1 and recovered["counts"]["conclusive"] == 0

    checks = [
        check("1", disposition="edge_below_threshold"),
        check("2", disposition="insufficient_depth"),
    ]
    result = report.summarize(
        [revision(1), revision(2, venue="polymarket_us")], checks, []
    )
    assert result["counts"]["verified"] == result["counts"]["skipped"] == 2
    assert (
        result["counts"]["known_credits"]
        == result["counts"]["sportsbook_requests"]
        == 1
    )
    assert result["counts"]["groups"] == 1

    # One interval, two versions. The first, weaker revision has the
    # only two-leg verdict. The second never passed capacity admission.
    changes = [
        revision(1, rule_id="0", ev="1/50", book="a"),
        revision(2, rule_id="1", ev="1/20", book="b", opportunity_id="1", purchase_range=True),
    ]
    for scope in ({"rule_id": "1"}, {"min_ev": "4"}, {"book": "b"}):
        for status in ("both", "conclusive"):
            assert not report.summarize(changes, checks[:1], [], filters=dict(scope, checked=status))["rows"]
        missing = report.summarize(changes, checks[:1], [], filters=dict(scope, checked="missing"))
        item, = missing["rows"]
        assert item["matching_revision_ids"] == ["2"]
        assert item["range_gap_revision_id"] == "2"
        assert item["revisions"][0]["attempts"][0]["conclusive"]
        assert missing["counts"]["revisions"] == 1
        assert not any(missing["counts"][field] for field in
                       ("covered", "verified", "attempts", "known_credits", "groups", "skipped"))
        assert missing["metrics"]["verification_coverage"] == dict(numerator=0, denominator=1)
        assert missing["uncovered_reasons"] == {"verification_capacity": 1}
    scoped = report.summarize(changes, checks[:1], [], filters={"rule_id": "0", "checked": "both"})
    assert scoped["rows"][0]["latest_revision_id"] == "1"
    assert scoped["counts"]["known_credits"] == scoped["counts"]["verified"] == 1
    assert scoped["counts"]["purchase_range"] == 0
    assert not report.summarize(changes, checks[:1], [], filters={"rule_id": "0", "min_ev": "4"})["rows"]


def test_independent_census_distinguishes_twenty_origins_from_one_actionable_check():
    import json
    from scripts.reconcile_market_opportunities import by_game_venue, census, reconcile

    tape, intervals, revisions = [], [], []
    for i in range(20):
        key = str(i)
        # A synthetic fair 50-cent contract with a 48-cent debit.
        event = dict(offer_id=key, cause='opening', eligible=True, terms='48', expected_profit='2',
                     debit='48', purchase_range=True)
        tape.extend([dict(event, cause='zero', expected_profit='0'), event, dict(event, cause='renew')])
        intervals.append(dict(opportunity_id=key, origin_revision_id=key, latest_revision_id=key, revision_count=1))
        proof = dict(ev='1/24', purchase_range=True, cause='opening')
        revisions.append(dict(id=key, offer_id=key, opportunity_id=key, cause='opening', status='queued',
                              purchase_range='True', original=json.dumps(dict(markets=proof))))
    attempts = [dict(id='1', offer_id='0', opportunity_id='0', market_revision_id='0', markets_ev='1/24',
                     exchange_sent_at='sent', sportsbook_requested_at='sent', disposition='inconclusive',
                     main_decision='', paper_status='abstained')]
    expected = census(tape)
    result = reconcile(expected, intervals, revisions, attempts)
    assert not result['missing'] and not result['unsupported']
    assert result['metrics']['discovery_completeness'] == dict(numerator=20, denominator=20)
    assert result['metrics']['purchase_range_verification_coverage'] == dict(numerator=1, denominator=20)
    assert reconcile(expected, intervals[:-1], revisions[:-1], attempts)['missing'] == [('19', 'opening')]
    missing, = by_game_venue([dict(tape[-2], game='g', venue='kalshi')],
                             census(tape[-3:]), [], [], [])
    assert missing['game'] == 'g' and missing['venue'] == 'kalshi'
    assert missing['metrics']['discovery_completeness'] == dict(numerator=0, denominator=1)
    assert missing['metrics']['purchase_range_verification_coverage'] == dict(numerator=0, denominator=0)
    filled = dict(attempts[0], main_decision=json.dumps(dict(winner='0')), paper_status='filled',
                  canonical_game_id='g', disposition='confirmed')
    for invalid in ([dict(filled, exchange_sent_at='', sent_at='')], [dict(filled, disposition='inconclusive')],
                    [filled, dict(filled, id='2')]):
        with pytest.raises(ValueError, match='unsupported or duplicate fill'):
            reconcile(expected, intervals, revisions, invalid)
    assert reconcile(census(tape[:-3]), intervals, revisions, attempts)['unsupported'] == [('19', 'opening')]
    with pytest.raises(ValueError, match='duplicate'):
        reconcile(expected, intervals, revisions + revisions[:1], attempts)


def test_census_tracks_alias_replacement_and_native_id_remapping():
    from scripts.reconcile_market_opportunities import by_game_venue, census, reconcile

    first = dict(offer_id='old', game='g', venue='kalshi', selection_key='home',
                 cause='open', eligible=True, terms='48', expected_profit='2',
                 debit='48', purchase_range=True)
    alias = dict(first, offer_id='new', cause='replace')
    remapped = dict(alias, game='corrected', cause='remap')
    tape = [first, alias, dict(offer_id='old', eligible=False),
            dict(alias, cause='renew'), remapped]
    expected = census(tape)
    assert {key: item[0] for key, item in expected.items()} == {
        ('old', 'open'): ('old', 'open'),
        ('new', 'replace'): ('old', 'open'),
        ('new', 'remap'): ('new', 'remap'),
    }
    intervals = [
        dict(opportunity_id='a', game='g', venue='kalshi', offer_id='old',
             origin_revision_id='1', latest_revision_id='2', revision_count=2),
        dict(opportunity_id='b', game='corrected', venue='kalshi', offer_id='new',
             origin_revision_id='3', latest_revision_id='3', revision_count=1),
    ]
    revisions = [
        dict(id=str(i), opportunity_id=oid, game=e['game'], offer_id=e['offer_id'],
             cause=e['cause'], status='queued', purchase_range='True',
             original=json.dumps(dict(markets=dict(ev='1/24', purchase_range=True, cause=e['cause']))))
        for i, (oid, e) in enumerate([('a', first), ('a', alias), ('b', remapped)], 1)
    ]
    attempts = [dict(id='1', opportunity_id='a', market_revision_id='2', offer_id='new',
                     canonical_game_id='g', venue='kalshi', markets_ev='1/24',
                     exchange_sent_at='sent', sportsbook_requested_at='sent',
                     disposition='inconclusive', main_decision='', paper_status='abstained')]
    result = reconcile(expected, intervals, revisions, attempts)
    assert not result['missing'] and not result['unsupported']
    assert result['metrics']['discovery_completeness'] == dict(numerator=2, denominator=2)
    groups = by_game_venue(tape, expected, intervals, revisions, attempts)
    assert {g['game']: g['metrics']['verification_coverage'] for g in groups} == {
        'g': dict(numerator=1, denominator=1), 'corrected': dict(numerator=0, denominator=1),
    }


def test_census_ends_interval_on_selection_change_or_current_alias_withdrawal():
    from scripts.reconcile_market_opportunities import census

    first = dict(offer_id='a', selection_key='home', cause='open', eligible=True,
                 terms='48', expected_profit='2', debit='48', purchase_range=True)
    changed = dict(first, selection_key='away', cause='change')
    returned = dict(first, offer_id='b', cause='return')
    tape = [first, changed, returned, dict(offer_id='b', eligible=False),
            dict(returned, cause='reopen')]
    expected = census(tape)
    assert len(expected) == 4
    assert all(key == item[0] for key, item in expected.items())


@pytest.mark.parametrize("disposition", ["confirmed", "price_moved", "insufficient_depth", "edge_below_threshold"])
def test_markets_require_outbound_proof_even_for_economic_rejections(monkeypatch, disposition):
    from app.storage import availability_checks as checks

    job = dict(original=dict(markets={"revision_id": 1}), committed_at=NOW)
    received = NOW + timedelta(seconds=1)
    exchange = dict(sent_at=received, response_at=received)
    sportsbook = dict(requested_at=received, received_at=received)
    monkeypatch.setattr(checks.availability_sportsbook, "combine", lambda *a, **kw: dict(disposition=disposition))
    for sent, requested, expected in [(received, received, disposition), (None, received, "inconclusive"),
                                      (received, None, "inconclusive"), (NOW, received, "inconclusive")]:
        evidence = dict(exchange=dict(exchange, sent_at=sent), sportsbook=dict(sportsbook, requested_at=requested))
        result = checks._verdict(job, evidence, received, None)
        assert result["disposition"] == expected


def test_export_gap_must_point_to_the_last_strong_revision_and_actual_attempt():
    from scripts.reconcile_market_opportunities import check_range_gaps

    manifest = dict(range_uncovered_reasons={"provider_budget": 1})
    changes = [dict(id=str(i), opportunity_id="a", purchase_range=str(i == 2)) for i in (1, 2, 3)]
    checks = [dict(id=str(i), opportunity_id="a", market_revision_id=str(i),
                   exchange_sent_at="sent", sportsbook_requested_at="" if i == 2 else "sent") for i in (1, 2, 3)]
    interval = dict(opportunity_id="a", range_gap_reason="provider_budget", range_gap_revision_id="2",
                    range_gap_attempt_id="2", range_gap_missing="sportsbook")
    check_range_gaps(manifest, [interval], changes, checks)
    for mismatch in (dict(range_gap_revision_id="3"), dict(range_gap_attempt_id="1"),
                     dict(range_gap_missing="both"), dict(range_gap_reason="stopped")):
        with pytest.raises(ValueError, match="purchase-range gap"):
            check_range_gaps(manifest, [dict(interval, **mismatch)], changes, checks)


@pytest.mark.parametrize(
    "minutes,group",
    [
        (5, "Outside window"),
        (6, "5–15 min"),
        (15, "5–15 min"),
        (16, "15–30 min"),
        (30, "15–30 min"),
        (31, "30–60 min"),
        (60, "30–60 min"),
        (61, "Outside window"),
    ],
)
def test_main_fill_time_boundary(minutes, group):
    assert main_report.timing(fill(45 - minutes)) == group


def test_incident_scope_counts_shared_request_and_requires_comparable_recovery():
    from app.research.paper_review import incidents

    def revision(key, second, reason, league='NBA'):
        at = (NOW + timedelta(seconds=second)).isoformat()
        attempt = dict(outcome='inconclusive' if reason else 'economic_skip',committed_at=at,
                       sportsbook_status='blocked' if reason else 'confirmed',sportsbook_reason=reason,
                       sportsbook_timely=True,sportsbook_persisted_at=at,sportsbook_requested_at=at,
                       sportsbook_request_id='shared',conclusive=not reason,explanation=reason,
                       selected=False,persisted_at=at)
        return dict(id=key,opportunity_id=key,venue='kalshi',game='game',status='checking',
                    attempts=[attempt],family='total',league=league)

    failed = [revision(str(i),1,'sgo_http_429') for i in range(2)]
    other = revision('other',2,None,'NFL')
    incident, = incidents([*failed,other])
    assert (incident['state'],incident['requests'],incident['intervals'],incident['games']) == ('new',1,2,1)
    recovered = revision('ok',3,None)
    success, = incidents([*failed,other,recovered])
    assert success['state']=='recovered' and success['id']==incident['id']
    again = revision('miss',7,'sgo_http_429')
    again['attempts'][0]['sportsbook_request_id']='another'
    relapse, = incidents([*failed,other,recovered,again],(NOW,NOW+timedelta(seconds=10)))
    assert (relapse['state'],relapse['requests'],relapse['prior'],relapse['recent'])==('recurring',2,2,1)
    missing = revision('no_line',1,'reference_exact_pair_unavailable')
    unrelated = dict(recovered, game='elsewhere', id='elsewhere')
    assert incidents([missing,unrelated])[0]['state']=='new'
    assert incidents([missing,recovered])[0]['state']=='recovered'
    for cause in ('reference_line_missing','reference_exact_pair_unavailable'):
        failed_line = dict(revision('no_quote',1,cause),book='fanduel')
        def later(book,game='game'):
            return dict(recovered,game=game,book='fanduel',
                        attempts=[dict(recovered['attempts'][0],checked_reference_book=book)])
        assert incidents([failed_line,later('fanduel','another')])[0]['state']=='new'
        assert incidents([failed_line,later('draftkings')])[0]['state']=='new'
        assert incidents([failed_line,later('fanduel')])[0]['state']=='recovered'
    attempt = recovered['attempts'][0]
    attempt.update(selected=True,paper_status='unfilled',paper_finished_at=attempt['persisted_at'],
                   execution_reason='below_minimum_quantity')
    assert not incidents([recovered])
    attempt.update(paper_status='filled',execution_reason='filled',grades=[
        dict(grade=dict(state=state), recorded_at=(NOW+timedelta(seconds=i)).isoformat())
        for i,state in enumerate(('pending','unresolved','win'))])
    corrected, = incidents([recovered])
    assert corrected['stage']=='grading' and corrected['state']=='recovered'
