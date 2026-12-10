"""Audit readers keep missing and retained evidence distinct without opening provider bodies."""
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import patch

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


def test_foreground_audit_joins_only_retained_review_fields(tmp_path):
    start = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
    end = start + timedelta(minutes=5)
    path = tmp_path / 'foreground.json'
    path.write_text(json.dumps([dict(name='predict-follow-visible', detail=dict(operation_id='b' * 32,
        observed_at=start.isoformat(), revisions=['c' * 64], response_to_visible_ms=24.125,
        unrelated='redacted marker'))]))
    report = _foreground(Scope(start, end), path)
    assert report == dict(state='observed', rows=[dict(operation_id='b' * 32, surface='follow',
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
