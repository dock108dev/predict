"""Audit readers keep missing and retained evidence distinct without opening provider bodies."""
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import patch

import pytest

from app.collection.original_receipts import writable
from app.dashboard.data_flow_audit import Scope, _foreground, _original_index, _research_section


def test_original_audit_handles_mixed_missing_and_retained_receipt_ids(tmp_path):
    root = tmp_path / 'originals'
    digest = 'a' * 64
    with writable(root) as db:
        db.execute('INSERT INTO receipt VALUES (?,?,?,?)', ('capture', digest, '2026-12-10T15:00:00Z', '{}'))
    # Reading the report checks manifest and file presence without decoding the body.
    (root / (digest + '.json.gz')).write_bytes(b'raw body should never be opened')
    report = _original_index({digest, None, 'not-a-digest'}, root)
    assert report['receipts'] == {digest: [dict(id='capture', received_at='2026-12-10T15:00:00Z',
                                                store='ordinary', body_present=True)]}
    assert report['available']


@pytest.mark.parametrize('surface', ['inspector', 'follow'])
def test_foreground_audit_joins_only_retained_review_fields(tmp_path, surface):
    start = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
    end = start + timedelta(minutes=5)
    path = tmp_path / 'foreground.json'
    path.write_text(json.dumps([dict(name=f'predict-{surface}-visible', detail=dict(operation_id='b' * 32,
        observed_at=start.isoformat(), revisions=['c' * 64], response_to_visible_ms=24.125,
        unrelated='redacted marker'))]))
    report = _foreground(Scope(start, end), path)
    assert report == dict(state='observed', rows=[dict(operation_id='b' * 32, surface=surface,
        disposition='visible', publication_id=None, revisions=['c' * 64], observed_at=start,
        response_to_visible_ms=24.125)])


def test_audit_redacts_unknown_legacy_acquisition_details():
    start = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
    rows = [dict(research_reason='legacy exception: opaque response body', working_disposition='legacy unknown'),
            dict(research_reason='working_surface_only', working_disposition='committed')]
    with patch('app.dashboard.data_flow_audit._section', return_value=dict(state='observed', rows=rows)):
        section = _research_section(None, Scope(start, start+timedelta(minutes=1)))
    assert section['rows'] == [
        dict(research_reason='acquisition_failure_unclassified', working_disposition='unclassified'),
        dict(research_reason='working_surface_only', working_disposition='committed')]


def test_board_overlay_uses_both_publication_ids(tmp_path):
    at = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
    scope = Scope(at, at + timedelta(minutes=1))
    path = tmp_path / 'board.json'
    version = 'a' * 32 + '-' + 'b' * 32
    entry = dict(name='predict-dashboard-visible', detail=dict(operation_id='c' * 32,
                 observed_at=at.isoformat(), revisions=['d' * 64], publication_id=version))
    path.write_text(json.dumps([entry]))
    assert _foreground(scope, path)['rows'][0]['publication_id'] == version
    entry['detail']['publication_id'] += '-extra'
    path.write_text(json.dumps([entry]))
    assert _foreground(scope, path)['state'] == 'unavailable'


def test_exact_novig_commit_joins_only_matching_visible_games_revision(tmp_path):
    from app.dashboard import data_flow_audit as audit
    from types import SimpleNamespace

    at = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
    offer_id, revision = 'a' * 64, 'b' * 64
    observed = at + timedelta(seconds=1)
    commit = at + timedelta(milliseconds=250)
    path = tmp_path / 'foreground.json'
    depth_at = observed + timedelta(seconds=2)
    path.write_text(json.dumps([dict(name=name, detail=dict(operation_id=key * 32,
        observed_at=when.isoformat(), revisions=[revision], novig=[
            dict(revision=revision, ready_at=commit.isoformat(), depth_visible=when == depth_at),
            dict(revision='e' * 64, depth_visible=True)])) for name, when, key in (
            ('predict-games-visible', depth_at, 'd'), ('predict-games-visible', observed, 'c'),
            ('predict-dashboard-superseded', observed, 'a'))]))
    offer = dict(offer_id=offer_id, revision=revision, native_receipts=['hash'], admitted_at=at, published_at=at,
                 book_received_at=at, book_valid_until=depth_at, reference_received_at=at,
                 matching='matched', ev=None)
    attempt = dict(operation_id='op', selected_at=at.isoformat(), validated_offers=[offer_id], response_at=at,
                   commit_observed_by=commit.isoformat())
    write = dict(operation_id='op', published_rows=1, receipt_id='novig:physical', commit_observed_by=commit.isoformat(),
                 exact_outcomes={offer_id: dict(revision=revision, contracts='20500')})
    data = ('158', dict(novig_attempts=[attempt], novig_writes=[write]),
            dict(offers=dict(rows=[offer]), research=dict(rows=[])))
    with patch.object(audit, '_record_sets', return_value=data), patch.object(audit, '_original_index', return_value={}):
        report = audit.report(Scope(at, at+timedelta(minutes=1), source='novig'),
                              prepared=SimpleNamespace(frame=lambda *_, **kwargs: {}),
                              state_root=tmp_path, foreground=path)
    row, = report['sections']['offers']['rows']
    assert row['receipt_id'] == 'novig:physical'
    assert row['latency_ms']['receipt_to_commit'] == 250
    assert row['first_visible'] == {'games': observed}
    assert row['paint'] == {'games': dict(operation_id='c' * 32, ready_at=commit,
        ready_to_visible_ms=750, reference_to_visible_ms=1000, depth_at=depth_at,
        depth_operation_id='d' * 32, receipt_to_depth_ms=3000, within_deadline=False)}
    assert report['sections']['novig_attempts']['rows'][0]['exact_outcomes'][offer_id]['contracts'] == '20500'
