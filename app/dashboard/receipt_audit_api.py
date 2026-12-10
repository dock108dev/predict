"""Passively read the receipt audit through the owner workspace."""

import asyncio
from datetime import datetime, timedelta, timezone
import re

from aiohttp import web
from psycopg import errors

from . import receipt_audit
from .data_flow_audit import MAX_BYTES, MAX_PAGE, MAX_ROWS, encode
from .local_security import PublicRequestError


PATH = '/api/admin/data-flow'
RECENT_WINDOW = timedelta(minutes=15)
READ_TIMEOUT = 7  # Same request budget as the T−10 Admin view.
READ_SLOTS = 2  # A changed filter can run while the superseded read unwinds.
FIELDS = frozenset(('start', 'end', 'source', 'disposition', 'game', 'identity',
                    'receipt', 'revision', 'page', 'limit'))
DATE_TIME = re.compile(
    r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-9]{2})'
)


def _time(value):
    if not DATE_TIME.fullmatch(value):
        raise ValueError
    return datetime.fromisoformat(value)


def _integer(query, name, default, maximum):
    value = query.get(name, str(default))
    if not re.fullmatch(r'[0-9]{1,2}', value) or not 1 <= int(value) <= maximum:
        raise PublicRequestError(f'Choose a {name} from 1 to {maximum}.')
    return int(value)


def _scope(query):
    if set(query) - FIELDS or any(len(query.getall(key)) != 1 for key in query):
        raise PublicRequestError('Unknown or repeated audit filter.')
    if 'receipt' in query and 'revision' in query:
        raise PublicRequestError('Choose one receipt or offer revision.')
    for key in ('source', 'disposition', 'game', 'identity', 'receipt', 'revision'):
        pattern = receipt_audit.REVISION if key == 'revision' else receipt_audit.IDENTITY
        if key in query and not pattern.fullmatch(query[key]):
            raise PublicRequestError(f'Invalid {key} filter.')
    if ('start' in query) != ('end' in query):
        raise PublicRequestError('Choose both interval times.')
    if 'start' in query:
        try:
            start, end = _time(query['start']), _time(query['end'])
        except ValueError:
            raise PublicRequestError('Use valid interval times with explicit time zones.') from None
    else:
        end = datetime.now(timezone.utc)
        start = end - RECENT_WINDOW
    page = _integer(query, 'page', 1, MAX_PAGE)
    limit = _integer(query, 'limit', 25, MAX_ROWS)
    try:
        return receipt_audit.ReceiptScope(start, end, source=query.get('source'), disposition=query.get('disposition'),
                                          game=query.get('game'), receipt=query.get('receipt'),
                                          revision=query.get('revision'), page=page, limit=limit,
                                          identity=query.get('identity'))
    except (ValueError, OverflowError):
        raise PublicRequestError('Choose supported filters and an interval of at most 24 hours.') from None


def mount(app):
    active = set()

    def done(task):
        active.discard(task)
        if not task.cancelled():
            task.exception()

    def packet(scope):
        return encode(receipt_audit.report(scope)).encode('utf-8')

    async def read(request):
        scope = _scope(request.query)
        if len(active) >= READ_SLOTS:
            raise web.HTTPTooManyRequests(reason='Audit reads are busy. Try again shortly.',
                                          headers={'Retry-After': '1'})
        task = asyncio.create_task(asyncio.to_thread(packet, scope))
        active.add(task)
        task.add_done_callback(done)
        try:
            async with asyncio.timeout(READ_TIMEOUT):
                payload = await asyncio.shield(task)
        except (TimeoutError, errors.QueryCanceled, errors.LockNotAvailable, errors.ConfigurationLimitExceeded):
            return web.json_response({'error': 'query_time_bound', 'provider_requests': 0,
                                      'scheduled_calculations': 0}, status=503)
        if len(payload) > MAX_BYTES:
            return web.json_response({'error': 'response_byte_limit', 'provider_requests': 0,
                                      'scheduled_calculations': 0}, status=422)
        return web.Response(body=payload, content_type='application/json')

    app.router.add_get(PATH, read, allow_head=False)
