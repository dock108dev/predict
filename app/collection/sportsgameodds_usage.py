"""Read only the nonsecret account facts required for safe dispatch."""
from datetime import datetime, timezone
import json

import aiohttp

URL = 'https://api.sportsgameodds.com/v2/account/usage'
INTERVALS = ('per-second', 'per-minute', 'per-hour', 'per-day', 'per-month')
UNLIMITED = 'unlimited'


def _field(bucket, *names):
    values = [bucket[name] for name in names if name in bucket]
    if not values:
        return None
    value = values[0]
    if any(type(other) is not type(value) or other != value for other in values[1:]):
        raise ValueError('usage field aliases conflict')
    return value


def _count_pair(maximum, current):
    count = current if current != 'n/a' else None
    if (maximum is not None and maximum != UNLIMITED and (type(maximum) is not int or maximum <= 0)
            or count is not None and (type(count) is not int or count < 0 or maximum is None)
            or type(maximum) is int and count is not None and count > maximum):
        raise ValueError('usage interval counts invalid')
    return maximum, count


def _interval(bucket):
    if not isinstance(bucket, dict):
        raise ValueError('usage interval invalid')
    max_requests, used_requests = _count_pair(_field(bucket, 'max-requests', 'maxRequestsPerInterval'),
                                             _field(bucket, 'current-requests', 'currentIntervalRequests'))
    max_objects, used_objects = _count_pair(_field(bucket, 'max-entities', 'maxEntitiesPerInterval'),
                                           _field(bucket, 'current-entities', 'currentIntervalEntities'))
    end = _field(bucket, 'currentIntervalEndTime', 'current-interval-end-time')
    reset = None
    if end not in (None, 'n/a'):
        if not isinstance(end, str):
            raise ValueError('usage interval end invalid')
        reset = datetime.fromisoformat(end.replace('Z', '+00:00'))
        if reset.tzinfo is None or reset.utcoffset() is None:
            raise ValueError('usage interval end invalid')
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
            raise ValueError('account inactive')
        buckets = data['rateLimits']
        if not isinstance(buckets, dict):
            raise ValueError('usage intervals invalid')
        intervals = {key: _interval(buckets[key]) for key in INTERVALS if key in buckets}
        monthly = intervals['per-month']
        limit, used = monthly['max_objects'], monthly['used_objects']
        requests = intervals['per-minute']['max_requests']
        if any(type(v) is not int for v in (limit, used, requests)):
            raise ValueError('account limits unavailable')
        tier = data.get('tier')
        if tier not in ('amateur', 'rookie', 'pro', 'all-star', 'allstar', None):
            tier = None
        return {'tier': tier, 'limit': limit, 'used': used, 'requests_per_minute': requests,
                'reset_at': monthly['reset_at'], 'at': received_at, 'intervals': intervals}
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        raise ValueError('usage response invalid or insufficient') from None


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
            if response.status != 200 or response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
                raise RuntimeError('account usage unavailable')
            body = bytearray()
            async for chunk in response.content.iter_chunked(4096):
                if len(body) + len(chunk) > 65536:
                    raise RuntimeError('account usage response exceeded bound')
                body.extend(chunk)
            if api_key.encode() in body:
                raise RuntimeError('sensitive response suppressed')
            return parse_usage(bytes(body), at)
    except (aiohttp.ClientError, TimeoutError, OSError):
        raise RuntimeError('account usage request failed') from None
    finally:
        if owns:
            await session.close()
