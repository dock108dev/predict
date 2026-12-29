"""Exact time boundaries and selection ordering independent of receipt order."""
from copy import deepcopy
from datetime import timedelta
from itertools import permutations

import pytest

from app.comparison import main_first as policy
from app.comparison.current_pregame import ReferenceInputs, reference
from app.storage.sportsgameodds_reference import prepare_page
from tests.test_availability_sportsbook import AT, detection, fresh_page


def candidate(identity, ev, distance, probability='.4', family='spread'):
    return dict(id=identity, ev=ev, distance=distance, probability=probability, family=family,
                role='main' if distance == 0 else 'alternate')


def test_ranking():
    high = candidate('a','.065',1)
    main = candidate('b','.04',0)
    near = candidate('c','.033','.5','.45')
    far = candidate('d','.1',2,'1/3')
    total = candidate('e','.03',7,'0.499999999999999999999999999999999999','total')
    for rows, expected in [
        ([main,high],main), ([dict(main,ev='.015'),high],high), ([near,high,far],near),
        ([main,high,near,total],main), ([near,high,far,total],total),
        ([dict(high,distance='.5'),near],dict(high,distance='.5')),
        ([dict(high,id='z'),high],high), ([dict(total,reason='expired'),near],near),
        ([dict(main,id='third',ev='.039'),main],main),
    ]:
        for order in permutations(rows):
            assert policy.choose(order)[0] == expected


def test_unresolved_alternate_requires_fresh_role_in_markets_comparison():
    from app.storage.main_decisions import comparison

    def member(ident, role, status):
        row = dict(id=ident, revision='r', venue='kalshi', family='total', side='over', line='8.5')
        classification = dict(role=role, anchor='7.5', strike='8.5', distance='1')
        original = dict(markets=dict(revision_id=ident), row=row, classification=classification, cutoff='cut')
        return dict(id=ident, original=original, disposition=status,
                    result=dict(liquidity=dict(modeled_net_ev='.04')))

    main = member(1, 'main', 'confirmed')
    peer = member(2, 'alternate', 'inconclusive')
    same = peer['original']['classification']
    checked = dict(status='confirmed', timely=True, classification=same)
    for sports in ({}, dict(status='unverified', reason='main_anchor_missing'),
                   dict(checked, timely=False), dict(checked, classification=dict(same, role='main')),
                   dict(checked, classification=dict(same, anchor='9.5')), checked):
        peer['result']['sportsbook'] = sports
        for order in permutations([main, peer]):
            assert comparison(order)['winner'] == (1 if sports == checked else None)
    # Archived policy comparisons used the originally known role.
    peer['result'].clear()
    for row in main, peer:
        del row['original']['markets']
    assert comparison([peer,main])['winner'] == 1


@pytest.mark.parametrize('role,opens',[('main',60),('alternate',30)])
def test_boundaries(role, opens):
    for seconds in (opens*60+1,opens*60,opens*60-1,301,300,299):
        assert (policy.window(timedelta(seconds=seconds),role) is None) == (300 < seconds <= opens*60)


def test_selected_book_missing_and_conflicting_anchors():
    original = detection()
    record = original['record']
    raw = prepare_page(fresh_page())
    for kind in ('complete','missing','contradictory','multiple'):
        rows = deepcopy(raw)
        if kind == 'missing':
            rows = [r for r in rows if r['facts']['venue'] != 'fanduel' or r['facts']['alternate']]
        elif kind == 'contradictory':
            next(r['facts'] for r in rows if r['facts']['venue']=='fanduel' and r['facts']['alternate'])['alternate'] = False
        elif kind == 'multiple':
            rows += [dict(r, facts=dict(r['facts'],line='10.5')) for r in rows if not r['facts']['alternate']]
        inputs = ReferenceInputs({'game':rows})
        ref = reference(record, inputs, at=AT)
        if kind == 'complete':
            role = policy.classify(record, ref, inputs, AT)
            assert (role['role'],role['anchor'],role['distance']) == ('alternate','17/2','1')
        else:
            with pytest.raises(ValueError, match='anchor|classification'):
                policy.classify(record, ref, inputs, AT)


@pytest.mark.parametrize('side,signed',[('away','+7.5'),('home','-7.5')])
def test_equivalent_spreads(side,signed):
    record = detection()['record']
    record['market_identity']['family'] = 'spread'
    record['selection'].update(predicate='cover',participant=record['event'][side],signed_line=signed)
    rows = prepare_page(fresh_page())
    for r in rows:
        q = r['facts']
        home = q['side'] == 'over'
        q.update(market='spread', side='home' if home else 'away', line=('-' if home else '')+q['line'])
    inputs = ReferenceInputs({'game':rows})
    ref = reference(record, inputs, at=AT)
    role = policy.classify(record,ref,inputs,AT)
    assert (role['strike'],role['anchor'],role['distance']) == ('-15/2','-17/2','1')


def test_six_games_overlap_in_pairs_with_maintenance_between_transactions(monkeypatch):
    from contextlib import nullcontext
    from threading import Barrier
    from unittest.mock import MagicMock
    from app.storage import main_sampler as sampler

    first, second = MagicMock(), MagicMock()
    run = dict(id='running', started_at=AT, paper_policy=policy.POLICY, pressure=False)
    first.execute.return_value.fetchall.return_value = [
        dict(game=str(i), kickoff=AT+timedelta(minutes=20), at=AT, changed=AT, members=3, revision=1)
        for i in range(6)]
    monkeypatch.setattr(sampler.availability, 'active_run', lambda db: run)
    monkeypatch.setattr(sampler.main_decisions, 'resolve', lambda db: None)
    monkeypatch.setattr(sampler, 'monotonic', iter([0, 0, 3, 3, 6, 6]).__next__)
    seen, turns, cache = {}, [], {}
    pair = Barrier(2, timeout=3)

    def sample(db, active, game, kickoff, *, writes):
        assert active is run
        assert db is (second if int(game) % 2 else first)
        pair.wait()
        seen[game] = db
        return AT, None

    monkeypatch.setattr(sampler, '_timed_game', sample)
    sampler.sample(first, cache, connector=lambda: nullcontext(second), maintain=lambda db: turns.append(len(seen)))
    assert turns == [2, 4]
    assert set(seen) == set(cache) == set('012345')


def test_screening_counts_include_omitted_lines_but_not_group_refusals():
    from app.storage.main_measurements import _screening

    window = dict(omitted=10, lines=[dict(observations=3)], candidates=5,
                  reasons=dict(stale=7, reference_missing=1, edge_below_threshold=2,
                               alternate_not_open=1, comparison_capacity=1))
    assert _screening(window) == dict(seen=13, evaluated=5, skipped=2, rejected=1, qualified=2, stale=7)
    window['reasons']['other'] = 1
    assert _screening(window)['qualified'] is None


def test_purchase_scope_excludes_closed_alternates_and_separates_pre_upgrade_history():
    from app.storage.main_measurements import _summary

    rows = [dict(role='main', reason='edge_below_threshold', covered=True),
            dict(role='alternate', reason='stale', covered=False),
            dict(role='alternate', reason='edge_below_threshold', covered=True)]
    for i, row in enumerate(rows):
        row.update(name='Game', id=str(i), venue='kalshi', family='total', period='full_game',
                   side='over', line=str(i), price='1/2', probability=None, ev=None, liquidity=None,
                   age=0, anchor=None, revision='a')
    start = AT+timedelta(minutes=45)
    w = _summary({}, rows, 'main', start, AT, gap=False)
    assert w['max_qualifying'] == 0 and not w['gaps']
    assert w['purchase'] == dict(since=AT.isoformat(), waiting=2, unclassified=0, seen=1,
                                  evaluated=1, qualified=0, skipped=1, rejected=0, stale=0, reference=0)
    unknown = dict(rows[1], role='unknown', reason='reference_missing')
    partial = _summary({}, [rows[0],unknown], 'main', start, AT, gap=False)
    assert partial['max_qualifying'] is None and partial['purchase']['unclassified'] == 1
    assert partial['purchase']['unclassified_reasons'] == {'reference_missing': 1}
    assert partial['purchase']['seen'] == partial['purchase']['skipped'] == 1
    assert partial['purchase']['reference'] == 0 and partial['reasons']['reference_missing'] == 1
    older = _summary({}, rows, 'both', start, AT, gap=False)
    del older['purchase']
    _summary(older, rows, 'main', start, AT+timedelta(seconds=30), gap=False)
    assert older['earlier_screening']['seen'] == 3 and older['earlier_screening']['stale'] == 1
    assert older['purchase']['seen'] == 1 and older['purchase']['stale'] == 0


def test_purchase_version_resets_peaks_gaps_and_line_history_without_discarding_prior():
    from app.storage.main_measurements import _summary, PURCHASE_VERSION

    start = AT + timedelta(minutes=20)
    row = dict(role='main', reason='edge_below_threshold', id='first')
    window = _summary({}, [row], 'both', start, AT, gap=False)
    window.pop('measurement_version')
    assert window['max_qualifying'] == 0
    unknown = dict(row, role='unknown', reason='reference_missing', covered=False)
    _summary(window, [unknown], 'both', start, AT+timedelta(seconds=30), gap=False)
    assert window['measurement_version'] == PURCHASE_VERSION
    assert window['earlier_window']['max_qualifying'] == 0
    assert window['earlier_window']['lines'][0]['id'] == 'first'
    assert window['max_qualifying'] is None and not window['eligible']
    assert window['samples'] == window['gaps'] == window['purchase']['unclassified'] == 1
    assert not window['lines'] and window['purchase']['seen'] == 0
    _summary(window, [dict(row, reason=None), unknown], 'both', start, AT+timedelta(seconds=60), gap=False)
    assert window['max_qualifying'] == 1 and window['gaps'] == 2
    assert _summary({}, [row], 'both', start, AT, gap=True)['max_qualifying'] is None


def test_version_upgrade_preserves_totals_when_legacy_detail_fills_the_row(monkeypatch):
    from hashlib import sha256
    from app.storage import main_measurements as measurements

    start = AT + timedelta(minutes=45)
    old = {}
    for tick in range(3):
        rows = [dict(id=sha256(str(i).encode()).hexdigest(), venue='kalshi', family='total',
                     role='main', price=f'{50+i+tick}/100', reason='edge_below_threshold',
                     revision=sha256(f'{i}/{tick}'.encode()).hexdigest()) for i in range(5)]
        measurements._summary(old, rows, 'main', start, AT+timedelta(seconds=30*tick), gap=False)
    del old['measurement_version'], old['purchase']
    limit = len(measurements._pack(old))
    monkeypatch.setattr(measurements, 'WINDOW_LIMIT', limit)
    prior_end = old['last_at']
    missing = dict(role='unknown', reason='reference_exact_pair_unavailable', covered=False)
    measurements._summary(old, [missing], 'main', start, AT+timedelta(seconds=90), gap=False)
    packed = measurements._pack(old)
    assert len(packed) <= limit
    new = measurements._unpack(packed)
    earlier = new['earlier_window']
    assert earlier['omitted'] > 0 and new['omitted'] == 0
    assert earlier['last_at'] == prior_end and earlier['samples'] == 3
    assert new['earlier_screening'] == measurements._screening(earlier)
    assert new['earlier_screening']['seen'] == new['earlier_screening']['skipped'] == 15
    assert new['max_qualifying'] is None and earlier['max_qualifying'] == 0
    assert new['purchase']['unclassified_reasons'] == {'reference_exact_pair_unavailable': 1}


def test_peaks_separate_cohorts_across_versions_and_missing_intervals():
    from app.storage.main_measurements import peak_counts, PURCHASE_VERSION

    before = AT.isoformat()
    after = (AT + timedelta(seconds=30)).isoformat()
    old = dict(first_at=before, last_at=before, eligible=True, max_qualifying=0, gaps=0)
    current = dict(first_at=after, last_at=after, eligible=True, max_qualifying=1,
                   measurement_version=PURCHASE_VERSION, gaps=1, earlier_window=old)
    game = dict(windows={'main':current}, attempts=1,
                cohorts=[dict(phase='main', at=before, members=2)])
    lost = dict(windows={}, attempts=1, cohorts=[dict(phase='both', at=after, members=3)])
    counts = peak_counts([game, lost, dict(windows={'early':old}, attempts=0)])
    assert set(counts) == {PURCHASE_VERSION, 'legacy', 'comparison-only'}
    assert counts['legacy']['multiple'] == 1 and counts['legacy']['without_comparison'] == 0
    assert counts[PURCHASE_VERSION]['one'] == counts[PURCHASE_VERSION]['incomplete_positive'] == 1
    assert counts[PURCHASE_VERSION]['without_comparison'] == 1
    assert counts['comparison-only']['multiple'] == counts['comparison-only']['incomplete_positive'] == 1


def test_reusing_reciprocal_math_always_checks_new_witnesses_and_eligibility():
    from app.comparison.current_pregame import _pair_prices

    record = detection()['record']
    rows = prepare_page(fresh_page())
    first = reference(record, ReferenceInputs({'game': rows}), at=AT)
    before = _pair_prices.cache_info().hits
    for row in rows:
        row['revision'] = 'next-revision'
    again = reference(record, ReferenceInputs({'game': rows}), at=AT)
    assert _pair_prices.cache_info().hits > before
    assert first['probability'] == again['probability']
    assert all(q['input_revision'] == 'next-revision' for q in again['prices'])
    for row in rows:
        if row['facts']['side'] == again['selected_outcome']:
            row['facts']['price_american'] = '+450'
    changed = reference(record, ReferenceInputs({'game': rows}), at=AT)
    assert changed['probability'] != again['probability']
    with pytest.raises(ValueError, match='reference_exact_pair_unavailable'):
        reference(record, ReferenceInputs({'game': rows}), at=AT + timedelta(days=1))
    for row in rows:
        row['facts']['available'] = False
    with pytest.raises(ValueError, match='reference_exact_pair_unavailable'):
        reference(record, ReferenceInputs({'game': rows}), at=AT)


def test_early_refresh_uses_individual_snapshot_clock(monkeypatch):
    from unittest.mock import MagicMock
    from app.storage import main_sampler as sampler

    db = MagicMock()
    slate = dict(game='NHL', kickoff=AT+timedelta(hours=5), at=AT, changed=AT, members=60, revision=1)
    db.execute.return_value.fetchall.return_value = [slate]
    db.execute.return_value.fetchone.return_value = {'at': AT+timedelta(seconds=4)}
    monkeypatch.setattr(sampler.availability, 'active_run', lambda db: dict(
        id='run', started_at=AT, paper_policy=policy.POLICY, pressure=False))
    monkeypatch.setattr(sampler.main_decisions, 'resolve', lambda db: None)
    reads, cache = [], {}
    monkeypatch.setattr(sampler, '_read', lambda db, run, game, kickoff, at, writes: reads.append(at))
    for elapsed in (0, 300, 304):
        slate['at'] = AT + timedelta(seconds=elapsed)
        if elapsed:
            db.execute.return_value.fetchone.return_value = {'at': slate['at'] + timedelta(seconds=1)}
        sampler.sample(db, cache)
        if elapsed == 300:
            assert len(reads) == 1
    assert reads == [AT+timedelta(seconds=4), AT+timedelta(seconds=305)]
    assert cache['NHL'][1] == reads[-1]


def test_repeated_fresh_sides_do_not_hide_misses_or_unclassified_venues():
    from scripts.main_coverage import summarize

    a = dict(venue='kalshi', id='a', role='main', fresh=True, covered=True, reason=None)
    b = dict(a, id='b', fresh=False, covered=False, reason='stale')
    interrupted = dict(b, role='unknown', reason='stream_interrupted')
    summary = summarize([{'g1':[a,b], 'g2':[b], 'g3':[interrupted]}, {'g1':[a], 'g2':[]}])
    assert summary['lowest_fresh_share_game'] == 'g2'
    assert summary['without_classified_sides'] == ['g3']
    assert summary['empty_checks_by_game'] == {'g2':1}
    first, _, last = summary['by_game_venue_role']
    assert first['unique'] == first['fresh'] == 2 and first['ever_fresh'] == first['repeated'] == 1
    assert last['fresh'] is None and last['reasons'] == {'stream_interrupted':1}


def test_saved_screening_splits_only_the_three_policy_skips_and_survives_restart():
    from app.storage import main_measurements as m

    reasons = dict(edge_below_threshold=2186, effective_odds_out_of_range=958,
                   insufficient_displayed_size=174, confirmed_empty=2, comparison_capacity=8)
    counts = dict(seen=3323, evaluated=3321, qualified=1, rejected=3320, stale=2)
    saved = dict(reasons=reasons, purchase=counts, lines=[], omitted=3323,
                 earlier_screening=dict(counts), earlier_window=dict(reasons=reasons, lines=[]))
    loaded = m._unpack(m._pack(saved))
    for key in ('purchase', 'earlier_screening'):
        assert loaded[key] == dict(counts, skipped=3318, rejected=2)
    assert m._unpack(m._pack(loaded)) == loaded
    upcoming = [dict(role='main', reason=reason) for reason in (*m.SKIP_REASONS, 'confirmed_empty', None)]
    m._purchase_counts(loaded, upcoming, 'both', AT.isoformat())
    assert loaded['purchase'] == dict(counts, skipped=3321, rejected=3, qualified=2, seen=3328, evaluated=3326)
    assert counts['rejected'] == 3320


def test_saved_screening_with_unrecoverable_split_does_not_invent_rejections():
    from app.storage import main_measurements as m

    window = dict(reasons=dict(other=2, edge_below_threshold=1),
                  purchase=dict(seen=5, evaluated=4, qualified=1, rejected=3), lines=[])
    loaded = m._unpack(m._pack(window))
    assert loaded['purchase'] == dict(seen=5, evaluated=4, qualified=1, skipped=None, rejected=None)
    m._purchase_counts(loaded, [dict(role='main', reason='insufficient_displayed_size')], 'main', AT.isoformat())
    assert loaded['purchase']['evaluated'] == 5 and loaded['purchase']['skipped'] is None
