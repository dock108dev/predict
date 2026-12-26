"""Portable exact-book and reference invalidation contracts."""

import asyncio
import json
import os
from pathlib import Path
from datetime import timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.collection.native_trading import NativeTrading
from app.dashboard.local_security import PublicRequestError
from app.storage import native_trading_dashboard as board
from app.storage.native_trading_eligibility import current_reference_reason, dashboard_exclusion
from app.storage.store import stamp
from tests.pregame_fixture import AT


class EmptySQL:
    def __init__(self):
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append(str(query))
        return self

    def fetchall(self):
        return []

    def fetchone(self):
        return None

    def __iter__(self):
        return iter(())


@pytest.mark.parametrize('consumer', ['current', 'observed', 'coverage', 'detail'])
def test_pending_delivery_revokes_saved_reference_across_current_and_exact_reads(consumer):
    db, at = EmptySQL(), stamp(AT)
    if consumer in ('current', 'observed'):
        board._current_market_heads(db, parameters=dict(at=at, until=at+timedelta(hours=1)),
                                    at=at, timings={}, observed=consumer == 'observed')
    elif consumer == 'coverage':
        board.coverage(db, at=at)
    else:
        with pytest.raises(PublicRequestError, match='Exact native offer revision unavailable'):
            board.detail(db, dict(pull_id='native:saved', revision='saved', offer_id='one', market_id='one'), at=at)
    reads = [sql for sql in db.calls if 'reference_publication_reason' in sql]
    assert reads and all('native_trading_reference_pending' in sql for sql in reads)
    assert all("reference_delivery_revision" in sql for sql in reads)
    assert current_reference_reason(dict(reference_current=True,
        reference_publication_reason='native_reference_publication_pending')) == 'native_reference_publication_pending'


def test_due_quote_does_not_join_ordinary_writer_or_paid_admission(monkeypatch):
    async def exercise():
        at = stamp(AT)
        loop = asyncio.get_running_loop()
        ordinary_started, due_finished = asyncio.Event(), asyncio.Event()
        release_ordinary = Event()
        paid_idle = Event()
        service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set(),
                                  sink=SimpleNamespace(sgo_monitor_admission_idle=paid_idle))
        worker = NativeTrading(SimpleNamespace(service=service, _near_checkpoint=lambda: False), now=lambda: at)
        calls = []

        def write(rows, *, timing=None, exact_quote=False):
            calls.append((tuple(rows), exact_quote))
            if exact_quote:
                assert not paid_idle.is_set()
                assert not release_ordinary.is_set()
                loop.call_soon_threadsafe(due_finished.set)
                return dict(state='ready', published=1)
            loop.call_soon_threadsafe(ordinary_started.set)
            assert release_ordinary.wait(2)
            return dict(state='ready', published=1)

        monkeypatch.setattr(worker, 'write', write)
        # Start an ordinary writer before the paid turn overlaps it.
        paid_idle.set()
        ordinary = asyncio.create_task(worker.save({'ordinary': {'venue': 'kalshi'}}))
        await asyncio.wait_for(ordinary_started.wait(), 1)
        paid_idle.clear()
        timing = dict(pregame_main=True, independent_quote=True,
                      book_valid_until=(at+timedelta(seconds=5)).isoformat())
        due = asyncio.create_task(worker.save({'seq1652': {'venue': 'novig'}}, timing=timing))
        try:
            await asyncio.wait_for(due_finished.wait(), 1)
            assert await asyncio.wait_for(due, 1)
            assert not ordinary.done()
            assert timing['monitor_wait_ms'] == 0
            assert timing['local_publication_queue_ms'] < 500
        finally:
            release_ordinary.set()
            paid_idle.set()
            await ordinary
        assert calls == [(('ordinary',), False), (('seq1652',), True)]
        if report := os.environ.get('PREDICT_CI_REPORT_ROOT'):
            Path(report, 'novig-independent-portable-timing.json').write_text(json.dumps(dict(
                fixture='ordinary writer plus paid admission overlap', writer='mock; no SQL or HTTP',
                after=timing, before_retained=dict(sequence=1652, http_ms=346, local_queue_ms=67787,
                    paid_admission_ms=26860, advisory_lock_ms=1.911)), indent=2) + '\n')

    asyncio.run(exercise())


def test_execution_expiry_during_exact_projection_keeps_observation_and_original_deadline(monkeypatch):
    from contextlib import contextmanager
    from app.storage import native_trading

    at = stamp(AT)
    now = [at]

    class TransactionSQL(EmptySQL):
        committed = False
        rolled_back = False

        def fetchone(self):
            if 'pg_try_advisory_lock' in self.calls[-1]:
                return {'held': True}
            return super().fetchone()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        @contextmanager
        def transaction(self):
            try:
                yield
            except Exception:
                self.rolled_back = True
                raise
            else:
                self.committed = True

    db = TransactionSQL()
    service = SimpleNamespace(dispatch=True, globally_stopped=False, paused_sources=set(), runtime_id='fixture')
    worker = NativeTrading(SimpleNamespace(service=service), connector=lambda: db, now=lambda: now[0])
    book = dict(venue='novig', event_id='event', market_id='market',
                valid_until=(at+timedelta(seconds=5)).isoformat())

    def project(*args, exact_quote=False, **kwargs):
        assert exact_quote
        now[0] = at + timedelta(seconds=6)
        return dict(state='ready', published=1)

    monkeypatch.setattr(native_trading, 'publish', project)
    assert worker.write({'exact': book}, exact_quote=True)['published'] == 1
    assert db.committed and not db.rolled_back
    assert stamp(book['valid_until']) == at + timedelta(seconds=5) < now[0]


@pytest.mark.parametrize('gap', ['missing', 'expired', 'pending'])
def test_fresh_price_has_no_execution_authority_without_current_reference(gap):
    from app.storage.native_trading_quote import assess_quote
    from tests.test_native_trading_quote import AT as checked_at, FEE_MODE, joined_head

    updates = dict(reference_valid_until=None, valuation_reason='reference_unavailable') if gap == 'missing' else (
        dict(reference_checked_at=checked_at-timedelta(minutes=15)) if gap == 'expired' else
        dict(reference_publication_reason='native_reference_publication_pending'))
    head = joined_head(**updates)
    price = head['posted_probability']
    authority = assess_quote(head, at=checked_at, mode=FEE_MODE)
    assert not authority['eligible']
    assert head['posted_probability'] == price == '0.47'
    assert authority['book_valid_until'] > checked_at


def test_deferred_delivery_retains_exact_pair_revisions_even_when_withdrawn():
    from app.storage.native_trading import delivery_inputs
    from tests.test_native_trading_quote import offer, pair

    prices = pair('fanduel', 'spread', '-1.5', alternate=False)
    prices[0]['facts']['available'] = False
    unrelated = pair('fanduel', 'spread', '-2.5', alternate=True)
    record = offer('spread', 'home', '-1.5')
    record['event']['competition'] = 'NBA'
    inputs = delivery_inputs(record, prices + unrelated)
    assert set(inputs) == {row['id'] for row in prices}
    assert inputs[prices[0]['id']]['available'] is False
    assert all(inputs[row['id']]['revision'] == row['revision'] for row in prices)
    prices[0]['facts'].update(checked_receipt_sha256='same-body', checked_at='2026-12-20 03:00:00+00')
    prices[1]['facts'].update(checked_receipt_sha256='same-body', checked_at='2026-12-20 02:59:59+00')
    triggering = delivery_inputs(record, prices, receipt_sha256='same-body', received_at='2026-12-19T22:00:00-05:00')
    assert set(triggering) == {prices[0]['id']}


def test_reciprocal_rejection_has_one_receipt_item_and_both_exact_destinations(monkeypatch):
    from contextlib import contextmanager
    from app.collection import native_trading as collection
    from app.storage import receipt_audit

    @contextmanager
    def connection():
        yield EmptySQL()

    recorded = []
    monkeypatch.setattr(collection, 'observation_receipts', lambda observations: ())
    monkeypatch.setattr(receipt_audit, 'record_native', lambda *args: None)
    monkeypatch.setattr(receipt_audit, 'record_publication', lambda db, rows, outcomes: recorded.extend(outcomes))
    worker = NativeTrading(None, connector=connection)
    common = dict(venue='novig', event_id='event', market_id='market', sequence=1652,
                  receipts=[dict(receipt_id='novig:one', source='novig_public_v3')])
    pair = {side: dict(common, outcome_id=side) for side in ('home', 'away')}
    worker._record_quote_rejection(pair, 'native_publication_lock_timeout')
    assert len(recorded) == 1
    assert {row['outcome_id'] for row in recorded[0]['destinations']} == {'home', 'away'}
    assert recorded[0]['reason'] == 'native_publication_lock_timeout'


@pytest.mark.parametrize('patch, reason, funnel', [
    ({}, None, (1, 1, 1, 1, 1)),
    (dict(posted_probability='3/4'), None, (1, 1, 1, 1, 1)),
    (dict(fresh=False, book_reason='native_book_gap'), 'native_book_gap', (0, 0, 0, 0, 0)),
    (dict(posted_probability=None), 'confirmed_empty', (0, 0, 0, 0, 0)),
    (dict(posted_probability=None, book_observed=False), 'book_unobserved', (0, 0, 0, 0, 0)),
    (dict(execution_expired=True, posted_probability='4/5'), 'native_book_confirmation_expired', (1, 0, 0, 0, 0)),
    (dict(posted_probability='4/5', best_level_purchase_usd='0'), 'odds_outside_range', (1, 0, 0, 0, 0)),
    (dict(best_level_purchase_usd=None), 'displayed_size_unknown', (1, 1, 0, 0, 0)),
    (dict(best_level_purchase_usd='24.999'), 'below_minimum_size', (1, 1, 0, 0, 0)),
    (dict(reference_changed=True, valuation_gap='reference_revision_changed'),
     'reference_revision_changed', (1, 1, 1, 0, 0)),
    (dict(valuation_gap='fees_unknown'), 'fees_unknown', (1, 1, 1, 1, 0)),
])
def test_committed_depth_ranking_and_exact_pin_explanation(patch, reason, funnel):
    """The same head feeds ranked results, coverage counts and a previously pinned quote."""
    from fractions import Fraction

    db, at = EmptySQL(), stamp(AT)
    row = dict(venue='novig', snapshot_id='revision-1', game_closed=False, outside_window=False, active=True,
               fresh=True, book_observed=True, posted_probability='1/4', best_level_purchase_usd='25',
               reference_valid_until=at + timedelta(seconds=1), reference_current=True,
               reference_changed=False, valuation_gap=None, committed_depth={'modeled_net_ev': '-1/8'},
               committed_calculation={'status': 'negative'})
    row.update(patch)
    bounds = dict(stake=Fraction(25), longest=Fraction(1, 4), shortest=Fraction(3, 4))
    offers, coverage = board._rank_dashboard_depth(db, [row], at=at, mode=None, **bounds)
    assert db.calls == []  # Committed default depth must not reread a snapshot.
    assert tuple(coverage[key] for key in (
        'priced', 'in_odds_range', 'at_price_minimum', 'current_reference', 'modeled',
    )) == funnel
    assert coverage.get('execution_recheck', 0) == int(bool(patch.get('execution_expired')))
    if reason:
        assert not offers and 'dashboard_depth' not in row
        assert dashboard_exclusion(row, **bounds) == reason
    else:
        assert offers == [row] and row['net_ev'] == Fraction(-1, 8)
        assert row['published_calculation'] == {'status': 'negative'}
