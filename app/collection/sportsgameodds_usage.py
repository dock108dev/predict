"""Read only the nonsecret account facts required for safe dispatch."""
from datetime import datetime, timezone
import json

import aiohttp

URL = 'https://api.sportsgameodds.com/v2/account/usage'
INTERVALS = ('per-second', 'per-minute', 'per-hour', 'per-day', 'per-month')
UNLIMITED = 'unlimited'


class UsageReportInvalid(ValueError):
    def __init__(self, fact, *, observed_at=None, interval=None):
        super().__init__('usage response invalid or insufficient')
        self.fact = fact
        self.observed_at = observed_at
        self.interval = interval


class UsageRequestFailed(RuntimeError):
    def __init__(self, fact, *, observed_at=None):
        super().__init__('account usage request failed')
        self.fact = fact
        self.observed_at = observed_at


def _field(bucket, *names):
    values = [bucket[name] for name in names if name in bucket]
    if not values:
        return None
    value = values[0]
    if any(type(other) is not type(value) or other != value for other in values[1:]):
        raise UsageReportInvalid('provider_usage_field_alias_conflict')
    return value


def _count_pair(maximum, current):
    count = current if current != 'n/a' else None
    if (maximum is not None and maximum != UNLIMITED and (type(maximum) is not int or maximum <= 0)
            or count is not None and (type(count) is not int or count < 0 or maximum is None)
            or type(maximum) is int and count is not None and count > maximum):
        raise UsageReportInvalid('provider_usage_interval_counts_invalid')
    return maximum, count


def _interval(bucket):
    if not isinstance(bucket, dict):
        raise UsageReportInvalid('provider_usage_interval_invalid')
    max_requests, used_requests = _count_pair(_field(bucket, 'max-requests', 'maxRequestsPerInterval'),
                                             _field(bucket, 'current-requests', 'currentIntervalRequests'))
    max_objects, used_objects = _count_pair(_field(bucket, 'max-entities', 'maxEntitiesPerInterval'),
                                           _field(bucket, 'current-entities', 'currentIntervalEntities'))
    end = _field(bucket, 'currentIntervalEndTime', 'current-interval-end-time')
    reset = None
    if end not in (None, 'n/a'):
        try:
            reset = datetime.fromisoformat(end.replace('Z', '+00:00'))
        except (AttributeError, ValueError):
            raise UsageReportInvalid('provider_usage_interval_end_invalid') from None
        if reset.tzinfo is None or reset.utcoffset() is None:
            raise UsageReportInvalid('provider_usage_interval_end_invalid')
        reset = reset.astimezone(timezone.utc)
    return dict(max_requests=max_requests, used_requests=used_requests,
                max_objects=max_objects, used_objects=used_objects, reset_at=reset)


def parse_usage(body: bytes, received_at: datetime) -> dict:
    if not isinstance(body, bytes) or len(body) > 65536:
        raise ValueError('usage response size')
    if received_at.tzinfo is None or received_at.utcoffset() is None:
        raise ValueError('usage receipt time')
    try:
        value = json.loads(body)
        data = value['data']
        if value['success'] is not True or data['isActive'] is not True:
            raise UsageReportInvalid('provider_usage_account_inactive')
        buckets = data['rateLimits']
        if not isinstance(buckets, dict):
            raise UsageReportInvalid('provider_usage_intervals_invalid')
        intervals = {}
        for name in INTERVALS:
            if name in buckets:
                try:
                    intervals[name] = _interval(buckets[name])
                except UsageReportInvalid as exc:
                    exc.interval = name
                    raise
        for name in ('per-month', 'per-minute'):
            if name not in intervals:
                raise UsageReportInvalid('provider_usage_required_interval_missing', interval=name)
        monthly = intervals['per-month']
        limit, used = monthly['max_objects'], monthly['used_objects']
        requests = intervals['per-minute']['max_requests']
        if type(limit) is not int:
            raise UsageReportInvalid('provider_month_object_limit_unreported', interval='per-month')
        if type(used) is not int:
            raise UsageReportInvalid('provider_month_object_usage_unreported', interval='per-month')
        if type(requests) is not int:
            raise UsageReportInvalid('provider_minute_request_limit_unreported', interval='per-minute')
        tier = data.get('tier')
        if tier not in ('amateur', 'rookie', 'pro', 'all-star', 'allstar', None):
            tier = None
        return {'tier': tier, 'limit': limit, 'used': used, 'requests_per_minute': requests,
                'reset_at': monthly['reset_at'], 'at': received_at, 'intervals': intervals}
    except UsageReportInvalid as exc:
        exc.observed_at = received_at
        raise
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        raise UsageReportInvalid('provider_usage_envelope_invalid', observed_at=received_at) from None


async def read_usage(api_key: str, *, session=None) -> dict:
    if not isinstance(api_key, str) or not api_key or len(api_key) > 1024:
        raise ValueError('credential unavailable')
    owns = session is None
    if owns:
        session = aiohttp.ClientSession(auto_decompress=False, trust_env=False,
                    connector=aiohttp.TCPConnector(limit=1, force_close=True),
                    timeout=aiohttp.ClientTimeout(total=15))
        session._retry_connection = False
    try:
        async with session.get(URL, headers={'x-api-key': api_key, 'Accept-Encoding': 'identity'}, allow_redirects=False) as response:
            at = datetime.now(timezone.utc)
            if response.status != 200:
                raise UsageRequestFailed('provider_usage_http_failure', observed_at=at)
            if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
                raise UsageRequestFailed('provider_usage_encoding_unsupported', observed_at=at)
            body = bytearray()
            async for chunk in response.content.iter_chunked(4096):
                if len(body) + len(chunk) > 65536:
                    raise UsageRequestFailed('provider_usage_body_exceeds_bound', observed_at=at)
                body.extend(chunk)
            if api_key.encode() in body:
                raise UsageRequestFailed('provider_usage_sensitive_response_suppressed', observed_at=at)
            return parse_usage(bytes(body), at)
    except (aiohttp.ClientError, TimeoutError, OSError):
        raise UsageRequestFailed('provider_usage_transport_failure') from None
    finally:
        if owns:
            await session.close()
