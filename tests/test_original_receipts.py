import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.collection.original_receipts import (
    PROTECTED_DIRECTORY, PROTECTED_PAGE_RUNWAY, capture, encoded, lookup,
    protected_capacity, read, status, writable,
)
from app.collection.sportsgameodds_adapter import parse_page
from app.collection.sportsgameodds_current_rows import current_rows
from app.collection.sportsgameodds_transport import PageResponse
from tests.test_sportsgameodds_adapter import AT, response
from tests.test_sportsgameodds_collector import NOW, PARAMS, setup


def receipt():
    value = response()
    odds = value['data'][0]['odds']
    odds['player-test'] = dict(periodID='game', statID='rebounds', betTypeID='ou',
                               playerID='player-retained-only')
    value['data'][0]['results'] = {'game': {'home': {'points': '99'}, 'away': {'points': '98'}}}
    return PageResponse(200, json.dumps(value).encode(), AT, None)


def test_original_response_reparse_keeps_supported_identity_price_clocks_and_unsupported_fields(tmp_path):
    raw = receipt()
    original = parse_page(raw.body, raw.received_at)
    saved = capture(PARAMS, raw, root=tmp_path)
    metadata, restored = read(saved['id'], root=tmp_path)
    reparsed = parse_page(restored, metadata['received_at'])
    assert current_rows(reparsed, metadata['receipt_sha256']) == current_rows(original, original.receipt_sha256)
    assert reparsed.quotes == original.quotes
    assert b'player-retained-only' in restored
    assert saved['fields']['received_unsupported_markets'] == 1
    assert saved['fields']['other_markets'] == 'not_requested'
    assert saved['fields']['received_result_events'] == 1
    assert lookup(original.receipt_sha256, root=tmp_path)['state'] == 'retained'
    assert saved['gzip_bytes'] < saved['raw_bytes']
    assert saved['admission'] == 'not_inferred_from_retention'


def test_safe_scope_idempotency_and_identical_response_deduplication(tmp_path):
    raw = receipt()
    params = dict(PARAMS, cursor='private-provider-cursor')
    saved = capture(params, raw, root=tmp_path)
    assert capture(params, raw, root=tmp_path) == saved
    later = replace(raw, received_at='2026-11-10T20:01:00Z')
    assert capture(params, later, root=tmp_path)['id'] != saved['id']
    assert len(list(tmp_path.glob('*.json.gz'))) == 1
    assert saved['request_scope']['cursor'] == sha256(params['cursor'].encode()).hexdigest()
    assert 'private-provider-cursor' not in json.dumps(saved)
    assert status(root=tmp_path)['captured_receipts'] == 2
    with pytest.raises(ValueError):
        capture(dict(PARAMS, api_key='secret'), raw, root=tmp_path)


@pytest.mark.parametrize(('limits', 'reason'), [
    ({'max_bytes': 0}, 'compressed_byte_cap'),
    ({'max_receipts': 0}, 'receipt_count_cap'),
])
def test_retention_cap_reports_gap_without_deleting_prior_evidence(tmp_path, limits, reason):
    saved = capture(PARAMS, receipt(), root=tmp_path, **limits)
    assert saved['state'] == 'not_retained' and saved['reason'] == reason
    assert not list(tmp_path.glob('*.json.gz'))
    assert status(root=tmp_path)['gaps'][0]['reason'] == reason


def test_retention_resumes_after_previous_count_cap_without_rewriting_history(tmp_path):
    previous_cap = 16_384
    raw = receipt()
    saved = capture(PARAMS, raw, root=tmp_path, max_receipts=previous_cap)
    start = datetime.fromisoformat(raw.received_at)

    def existing_receipts():
        for offset in range(1, previous_cap):
            at = (start + timedelta(seconds=offset)).isoformat()
            identity = sha256(encoded([saved['receipt_sha256'], at, saved['request_scope'],
                                       saved['parser_version']])).hexdigest()
            metadata = dict(saved, id=identity, received_at=at)
            yield identity, saved['receipt_sha256'], at, encoded(metadata).decode()

    with writable(tmp_path) as manifest:
        manifest.executemany('INSERT INTO receipt VALUES (?,?,?,?)', existing_receipts())

    missed = replace(raw, body=raw.body + b' ', received_at=(start + timedelta(hours=5)).isoformat())
    with (patch('app.collection.original_receipts.gzip.compress') as compress,
          patch('app.collection.original_receipts.Path.glob') as scan):
        refusal = capture(PARAMS, missed, root=tmp_path, max_receipts=previous_cap)
        assert refusal['reason'] == 'receipt_count_cap'
        assert refusal['fields'] == saved['fields']
        compress.assert_not_called()
        scan.assert_not_called()
    next_raw = replace(raw, body=raw.body + b'  ', received_at=(start + timedelta(hours=6)).isoformat())
    recovered = capture(PARAMS, next_raw, root=tmp_path)

    assert recovered['state'] == 'retained'
    assert read(recovered['id'], root=tmp_path)[1] == next_raw.body
    assert read(saved['id'], root=tmp_path) == (saved, raw.body)
    assert lookup(sha256(missed.body).hexdigest(), root=tmp_path)['state'] == 'not_recorded'
    current = status(root=tmp_path)
    assert current['captured_receipts'] == previous_cap + 1
    assert current['receipt_cap'] == 32_768
    assert [(gap['reason'], gap['count']) for gap in current['gaps']] == [('receipt_count_cap', 1)]


def test_original_archive_retries_after_corruption_and_interrupted_reclaim(tmp_path):
    from app.collection import original_receipt_archive as archive

    raw = receipt()
    recorded = datetime.fromisoformat(raw.received_at)
    original = capture(PARAMS, raw, root=tmp_path, max_receipts=1)
    pack = archive.stage(tmp_path, at=recorded + timedelta(days=2))
    digest = pack['sha256']
    path = tmp_path / 'archive-v1' / (digest + '.zip')
    zipped = path.read_bytes()
    path.write_bytes(zipped[:-1] + bytes([zipped[-1] ^ 1]))
    with pytest.raises(ValueError, match='original archive pack integrity'):
        archive.reclaim(tmp_path, digest)
    assert read(original['id'], root=tmp_path) == (original, raw.body)
    path.write_bytes(zipped)
    assert archive.stage(tmp_path) == pack
    hot = tmp_path / (original['receipt_sha256'] + '.json.gz')
    unlink = type(hot).unlink

    def interrupted(path, *args, **kwargs):
        if path == hot:
            raise OSError('interrupted after archive acknowledgement')
        return unlink(path, *args, **kwargs)

    with patch.object(type(hot), 'unlink', interrupted):
        with pytest.raises(OSError, match='interrupted after'):
            archive.reclaim(tmp_path, digest)
    assert read(original['id'], root=tmp_path) == (original, raw.body)
    assert archive.reclaim(tmp_path, digest)['reclaimed'] == original['gzip_bytes']
    assert archive.reclaim(tmp_path, digest)['reclaimed'] == 0
    assert not hot.exists()
    assert read(original['id'], root=tmp_path) == (original, raw.body)
    assert lookup(original['receipt_sha256'], root=tmp_path)['integrity'] == 'sha256_verified'
    next_raw = replace(raw, body=raw.body+b' ', received_at=(recorded+timedelta(days=3)).isoformat())
    assert capture(PARAMS, next_raw, root=tmp_path, max_receipts=1)['state'] == 'retained'
    meter = status(root=tmp_path)
    assert (meter['captured_receipts'], meter['hot_receipts']) == (2, 1)


def test_disk_guard_and_corrupt_payload_do_not_claim_reparse(tmp_path):
    with patch('app.collection.original_receipts.shutil.disk_usage', return_value=SimpleNamespace(free=0)):
        saved = capture(PARAMS, receipt(), root=tmp_path)
    assert saved['reason'] == 'disk_free_floor'
    later = replace(receipt(), received_at='2026-11-10T20:01:00Z')
    saved = capture(PARAMS, later, root=tmp_path)
    payload, = tmp_path.glob('*.json.gz')
    payload.write_bytes(b'broken')
    assert lookup(saved['receipt_sha256'], root=tmp_path)['state'] == 'unavailable'
    assert capture(PARAMS, later, root=tmp_path)['reason'] == 'original_receipt_storage_error'
    with pytest.raises((OSError, EOFError, ValueError)):
        read(saved['id'], root=tmp_path)
    again = capture(PARAMS, replace(later, received_at='2026-11-10T20:02:00Z'), root=tmp_path)
    assert again['reason'] == 'original_receipt_storage_error'


def test_player_points_are_received_but_not_supported_and_bad_manifest_is_optional(tmp_path):
    raw = json.loads(receipt().body)
    raw['data'][0]['odds']['player-points'] = dict(periodID='game', statID='points', betTypeID='ou',
                                                sideID='over', statEntityID='player-id')
    saved = capture(PARAMS, replace(receipt(), body=json.dumps(raw).encode()), root=tmp_path)
    assert saved['fields']['received_supported_markets'] == 1
    assert saved['fields']['received_unsupported_markets'] == 2
    (tmp_path / 'manifest.sqlite3').write_bytes(b'bad sqlite database')
    assert status(root=tmp_path)['state'] == 'unavailable'
    assert lookup(saved['receipt_sha256'], root=tmp_path)['state'] == 'unavailable'


def test_passive_absent_manifest_and_transport_errors_never_create_retention(tmp_path):
    root = tmp_path / 'absent'
    assert lookup('a' * 64, root=root)['state'] == 'not_recorded'
    assert status(root=root)['state'] == 'not_started'
    assert not root.exists()
    assert capture(PARAMS, PageResponse(500, b'', AT, None), root=root)['state'] == 'not_retained'
    assert not root.exists()


def test_retention_full_never_changes_charge_or_successful_ingress_eligibility(tmp_path):
    raw = PageResponse(200, b'{"success":true,"data":[]}', NOW.isoformat(), None)
    collector, ledger, _, transport = setup(tmp_path, raw)
    collector.receipt_retainer = lambda params, raw: capture(params, raw, root=tmp_path / 'raw', max_bytes=0)
    page = asyncio.run(collector.fetch(PARAMS, 'private', now=NOW))
    assert not page.events
    assert (ledger.status('w')['charged'], ledger.status('w')['held']) == (1, 0)
    transport.fetch.assert_awaited_once()
    assert status(root=tmp_path / 'raw')['gaps'][0]['count'] == 1


@pytest.mark.parametrize('returned', [0, 2])
def test_corrupt_existing_gzip_records_gap_without_stranding_reservation(tmp_path, returned):
    event, = response()['data']
    body = json.dumps(dict(success=True, data=[dict(event, eventID=f'e{i}') for i in range(returned)])).encode()
    raw = PageResponse(200, body, NOW.isoformat(), None)
    archive = tmp_path / 'raw'
    saved = capture(PARAMS, raw, root=archive)
    path, = archive.glob('*.json.gz')
    damaged = bytearray(path.read_bytes())
    damaged[10] |= 0b110  # A valid gzip header followed by a reserved DEFLATE block type.
    path.write_bytes(damaged)
    collector, ledger, usage, transport = setup(tmp_path, raw)
    retention = []
    collector.receipt_retainer = lambda params, raw: retention.append(capture(params, raw, root=archive))

    page = asyncio.run(collector.fetch(PARAMS, 'private', now=NOW))

    assert len(page.events) == returned
    assert (ledger.status('w')['charged'], ledger.status('w')['held']) == (max(1, returned), 0)
    gap, = retention
    assert (gap['state'], gap['reason'], gap['receipt_sha256']) == (
        'not_retained', 'original_receipt_storage_error', saved['receipt_sha256'])
    recorded_gap, = status(root=archive)['gaps']
    assert (recorded_gap['reason'], recorded_gap['count'], recorded_gap['last_at']) == (
        gap['reason'], 1, raw.received_at)
    assert lookup(saved['receipt_sha256'], root=archive)['state'] == 'unavailable'
    with pytest.raises(ValueError, match='original receipt integrity failure'):
        read(saved['id'], root=archive)

    later = NOW + timedelta(minutes=1)
    usage.return_value.update(used=10 + max(1, returned), at=later)
    transport.fetch.return_value = PageResponse(200, b'{"success":true,"data":[]}', later.isoformat(), None)
    asyncio.run(collector.fetch(PARAMS, 'private', now=later))
    assert transport.fetch.await_count == 2
    assert (ledger.status('w')['charged'], ledger.status('w')['held']) == (max(1, returned) + 1, 0)


def test_worker_retention_follows_disposable_ledger_namespace(tmp_path):
    from app.collection.sportsgameodds_worker import SportsGameOddsWorker
    worker = SportsGameOddsWorker(SimpleNamespace(), ledger_path=tmp_path / 'fixture-ledger.sqlite3')
    asyncio.run(worker.retain_original(PARAMS, receipt()))
    assert worker.metrics['original_receipt']['state'] == 'retained'
    assert status(root=tmp_path / 'original-responses')['captured_receipts'] == 1


def test_protected_retention_survives_ordinary_saturation_and_reopens_both_lanes(tmp_path):
    raw = receipt()
    ordinary = capture(PARAMS, raw, root=tmp_path, max_receipts=1)
    later = replace(raw, body=raw.body + b' ', received_at='2026-11-10T20:01:00Z')
    assert capture(PARAMS, later, root=tmp_path, max_receipts=1)['reason'] == 'receipt_count_cap'
    assert protected_capacity(root=tmp_path)['reason'] is None
    saved = capture(PARAMS, later, root=tmp_path, protected=True, max_receipts=1)
    assert capture(PARAMS, later, root=tmp_path, protected=True, max_receipts=1) == saved
    assert read(saved['id'], root=tmp_path) == (saved, later.body)
    assert lookup(saved['receipt_sha256'], root=tmp_path)['captures'] == [saved]
    assert read(ordinary['id'], root=tmp_path) == (ordinary, raw.body)
    usage = status(root=tmp_path)
    assert usage['captured_receipts'] == usage['protected_tminus10']['captured_receipts'] == 1
    assert usage['protected_tminus10']['compressed_bytes'] == saved['gzip_bytes']
    assert usage['gaps'][0]['reason'] == 'receipt_count_cap'


@pytest.mark.parametrize(('settings', 'reason'), [
    ({'PROTECTED_MAX_RECEIPTS': 0}, 'protected_original_entry_capacity'),
    ({'PROTECTED_MAX_COMPRESSED_BYTES': PROTECTED_PAGE_RUNWAY - 1}, 'protected_original_byte_capacity'),
])
def test_protected_preflight_distinguishes_entry_and_byte_limits(tmp_path, settings, reason):
    with patch.multiple('app.collection.original_receipts', **settings):
        assert protected_capacity(root=tmp_path)['reason'] == reason


def test_preflight_checks_physical_disk_and_protected_manifest_independently(tmp_path):
    with patch('app.collection.current_storage_policy.shutil.disk_usage', return_value=SimpleNamespace(free=0)):
        assert protected_capacity(root=tmp_path)['reason'] == 'protected_original_disk_floor'
    assert not (tmp_path / PROTECTED_DIRECTORY).exists()
    assert protected_capacity(root=tmp_path)['reason'] is None
    (tmp_path / PROTECTED_DIRECTORY / 'manifest.sqlite3').write_bytes(b'damaged manifest')
    assert protected_capacity(root=tmp_path)['reason'] == 'protected_original_manifest_integrity'
    raw = receipt()
    ordinary = capture(PARAMS, raw, root=tmp_path)
    assert lookup(ordinary['receipt_sha256'], root=tmp_path)['state'] == 'retained'
    assert read(ordinary['id'], root=tmp_path) == (ordinary, raw.body)
