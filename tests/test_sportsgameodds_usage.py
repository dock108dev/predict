import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
from types import SimpleNamespace
import pytest

from app.collection.sportsgameodds_usage import UsageReportInvalid, UsageRequestFailed, parse_usage, read_usage

NOW = datetime(2026, 11, 10, tzinfo=timezone.utc)


def body():
    return {'success': True, 'data': {'isActive': True, 'tier': 'amateur', 'keyID': 'private',
        'rateLimits': {'per-minute': {'max-requests': 10},
                       'per-month': {'max-entities': 2500, 'current-entities': 11}}}}


def test_nonsecret_projection_does_not_invent_reset():
    value = parse_usage(json.dumps(body()).encode(), NOW)
    assert {key: val for key, val in value.items() if key != 'intervals'} == {
        'tier':'amateur', 'limit':2500, 'used':11, 'requests_per_minute':10, 'reset_at':None, 'at':NOW,
    }
    assert value['intervals']['per-minute']['used_requests'] is None


def test_evidenced_reset_and_bad_usage():
    raw = body()
    raw['data']['rateLimits']['per-month']['currentIntervalEndTime'] = '2026-12-10T00:00:00Z'
    assert parse_usage(json.dumps(raw).encode(), NOW)['reset_at'].month == 12
    raw['data']['rateLimits']['per-month']['current-entities'] = -1
    with pytest.raises(ValueError):
        parse_usage(json.dumps(raw).encode(), NOW)


def test_reports_live_interval_caps_with_no_invented_clock_or_account_identifiers():
    raw = body()
    raw['data'].update(tier='rookie', customerID='private', email='private@example.com', rateLimits={
        'per-second': {'max-requests': 'unlimited', 'max-entities': 'unlimited'},
        'per-minute': {'max-requests': 50, 'current-requests': 0, 'max-entities': 'unlimited'},
        'per-hour': {'max-requests': 50000, 'current-requests': 0, 'max-entities': 250000, 'current-entities': 0},
        'per-day': {'max-requests': 500000, 'current-requests': 265, 'max-entities': 3000000, 'current-entities': 342},
        'per-month': {'max-requests': 'unlimited', 'max-entities': 100000, 'current-entities': 63161},
    })
    data = parse_usage(json.dumps(raw).encode(), NOW)
    assert (data['limit'], data['used'], data['requests_per_minute'], data['reset_at']) == (100000, 63161, 50, None)
    assert set(data['intervals']) == set(raw['data']['rateLimits'])
    assert all(interval['reset_at'] is None for interval in data['intervals'].values())
    assert data['intervals']['per-second']['max_objects'] == 'unlimited'
    assert data['intervals']['per-second']['used_objects'] is None
    assert data['intervals']['per-day'] == dict(max_requests=500000, used_requests=265,
                                               max_objects=3000000, used_objects=342, reset_at=None)
    assert 'private' not in repr(data)


@pytest.mark.parametrize('invalid', [True, 0, -1, '100', []])
def test_invalid_optional_interval_caps_cannot_be_silently_discarded(invalid):
    raw = body()
    raw['data']['rateLimits']['per-hour'] = {'max-requests': invalid, 'current-requests': 0}
    with pytest.raises(ValueError, match='usage response invalid'):
        parse_usage(json.dumps(raw).encode(), NOW)


def test_documented_legacy_aliases_are_accepted_but_conflicting_fields_fail():
    raw = body()
    raw['data']['rateLimits']['per-hour'] = {'maxRequestsPerInterval': 50, 'currentIntervalRequests': 4,
        'maxEntitiesPerInterval': 'unlimited', 'currentIntervalEntities': 'n/a',
        'currentIntervalEndTime': '2026-11-10T01:00:00+01:00'}
    value = parse_usage(json.dumps(raw).encode(), NOW)['intervals']['per-hour']
    assert value == dict(max_requests=50, used_requests=4, max_objects='unlimited', used_objects=None, reset_at=NOW)
    raw['data']['rateLimits']['per-hour']['max-requests'] = 51
    with pytest.raises(UsageReportInvalid, match='usage response invalid') as rejected:
        parse_usage(json.dumps(raw).encode(), NOW)
    assert (rejected.value.fact, rejected.value.interval, rejected.value.observed_at) == (
        'provider_usage_field_alias_conflict', 'per-hour', NOW)


@pytest.mark.parametrize('status, fact', [(503, 'provider_usage_http_failure'), (None, 'provider_usage_transport_failure')])
def test_exempt_usage_failure_reports_http_or_transport_without_request_details(status, fact):
    @asynccontextmanager
    async def get(_url, **_kwargs):
        if status is None:
            raise OSError('private fixture request details')
        yield SimpleNamespace(status=status)

    with pytest.raises(UsageRequestFailed) as rejected:
        asyncio.run(read_usage('private-fixture-key', session=SimpleNamespace(get=get)))
    assert rejected.value.fact == fact
    assert (rejected.value.observed_at is not None) == (status is not None)
    assert 'private' not in str(rejected.value)
