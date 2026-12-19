"""Signed, server-side Novig v3 execution against the Paper host only."""

from base64 import b64encode
import asyncio
from datetime import timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import time
from urllib.parse import quote
from uuid import UUID

import httpx

from app.storage.store import encoded, now, stamp


PAPER_ENVIRONMENT = 'novig_paper'
PAPER_HOST = 'https://api.paper.novig.com'
PAPER_KEY_ID = 'NOVIG_PAPER_TRADING_KEY_ID'
PAPER_KEY_FILE = 'NOVIG_PAPER_TRADING_KEY_FILE'
STATUSES = ('PENDING', 'OPEN', 'FILLED', 'CANCELED', 'REJECTED')
PAPER_PROBE_SECONDS = 5
PAPER_PROBE_BYTES = 64 * 1024
PAPER_PEM_BYTES = 16 * 1024


class PaperProbeTooLarge(ValueError):
    """The signed status probe exceeded its response budget."""


class SubmissionUncertain(Exception):
    """The venue may have received an intent."""


def paper_connection():
    present = [key for key in (PAPER_KEY_ID, PAPER_KEY_FILE) if os.environ.get(key)]
    return dict(environment=PAPER_ENVIRONMENT, host=PAPER_HOST,
                state='configured_unverified' if len(present) == 2 else 'credentials_missing',
                missing=[key for key in (PAPER_KEY_ID, PAPER_KEY_FILE) if key not in present])


class NovigPaper:
    environment = PAPER_ENVIRONMENT

    def __init__(self, *, transport=None):
        from cryptography.hazmat.primitives.serialization import load_pem_private_key

        if paper_connection()['missing']:
            raise ValueError('Configure the server-side Novig Paper trading key and PEM file.')
        self.connection_id = UUID(os.environ[PAPER_KEY_ID])
        key_path = Path(os.environ[PAPER_KEY_FILE])
        if not key_path.is_absolute():
            raise ValueError('Configure an absolute server-side Paper key file path.')
        fd = os.open(key_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError('Configure a regular Paper PEM file.')
            key = stream.read(PAPER_PEM_BYTES + 1)
        if len(key) > PAPER_PEM_BYTES:
            raise ValueError('The Paper PEM file exceeded its read limit.')
        self._key = load_pem_private_key(key, password=None)
        self._transport = transport

    def _signed_request(self, method, path, *, query=None, body=None):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec, ed25519

        pairs = [(quote(str(k), safe=''), quote(str(v), safe='')) for k, v in (query or {}).items()]
        query_text = '&'.join(f'{k}={v}' for k, v in sorted(pairs))
        content = b'' if body is None else encoded(body)
        ts = str(time.time_ns() // 1_000_000)
        signing_text = '\n'.join(('NOVIG-V3', ts, method, path, query_text, sha256(content).hexdigest())).encode()
        if isinstance(self._key, ed25519.Ed25519PrivateKey):
            signature = self._key.sign(signing_text)
        elif isinstance(self._key, ec.EllipticCurvePrivateKey) and isinstance(self._key.curve, ec.SECP256R1):
            signature = self._key.sign(signing_text, ec.ECDSA(hashes.SHA256()))
        else:
            raise ValueError('Novig Paper needs a supported Ed25519 or P-256 signing key.')
        headers = {'Novig-Key-Id': str(self.connection_id), 'Novig-Timestamp': ts,
                   'Novig-Signature': b64encode(signature).decode(), 'Content-Type': 'application/json'}
        url = PAPER_HOST + path + ('?' + query_text if query_text else '')
        return url, headers, content

    def _request(self, method, path, *, query=None, body=None, timeout=8):
        url, headers, content = self._signed_request(method, path, query=query, body=body)
        with httpx.Client(transport=self._transport, timeout=timeout, follow_redirects=False, trust_env=False) as client:
            return client.request(method, url, headers=headers, content=content)

    async def probe(self, order_id=None):
        """One signed read with a whole-response deadline and a hard body limit."""
        path = f'/v3/orders/{UUID(order_id)}' if order_id else '/v3/orders'
        query = None if order_id else {'limit': 1}
        url, headers, content = self._signed_request('GET', path, query=query)
        headers['Accept-Encoding'] = 'identity'
        async with asyncio.timeout(PAPER_PROBE_SECONDS):
            async with httpx.AsyncClient(transport=self._transport, follow_redirects=False, trust_env=False) as client:
                async with client.stream('GET', url, headers=headers, content=content) as response:
                    response.raise_for_status()
                    if response.headers.get('content-encoding', 'identity').lower() != 'identity':
                        raise ValueError('Invalid Paper probe content encoding.')
                    if int(response.headers.get('content-length', 0)) > PAPER_PROBE_BYTES:
                        raise PaperProbeTooLarge()
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > PAPER_PROBE_BYTES:
                            raise PaperProbeTooLarge()
                        body.extend(chunk)
        value = json.loads(body)
        if not isinstance(value, dict) or (not order_id and not isinstance(value.get('items'), list)):
            raise ValueError('Invalid Paper probe result.')
        return value

    def _paper_order(self, order):
        if order['environment'] != self.environment or order['connection_id'] != self.connection_id:
            raise ValueError('Use the same Novig Paper connection that owns this intent.')

    def market(self, market_id):
        market_id = str(UUID(str(market_id)))
        response = self._request('GET', '/v3/catalog/markets/' + market_id)
        response.raise_for_status()
        body = response.json()
        if body.get('marketId') != market_id:
            raise ValueError('Novig Paper returned a different market.')
        return body

    def events(self, *, league, start_ms):
        return self._listing('/v3/catalog/events', league=league, status='OPEN_PREGAME',
                             startsAfter=start_ms - 1, startsBefore=start_ms + 1)

    def event_markets(self, event_id):
        return self._listing('/v3/catalog/markets', event=str(UUID(event_id)),
                             marketType='MONEY,SPREAD,TOTAL')

    def fresh_publication(self, path, *, seconds, query=None):
        from app.collection.novig_experiment_depth import HTTP_EVIDENCE, _cache_origin, _expiry, _fresh

        requested = stamp(now())
        response = self._request('GET', path, query=query)
        received = stamp(now())
        response.raise_for_status()
        receipt = {key: response.headers[key] for key in HTTP_EVIDENCE if key in response.headers}
        receipt.update(requested_at=requested.isoformat(), received_at=received.isoformat(),
                       sha256=sha256(response.content).hexdigest(), path=path)
        # Signed catalog reads normally have no cache header. Age and Date
        # still bound the evidence even when the origin serves an uncached body.
        receipt.setdefault('cache-control', 'no-store')
        if _fresh(receipt, received, seconds, allow_no_store=True):
            raise ValueError('paper_publication_stale')
        expires = (_cache_origin(receipt) + timedelta(seconds=seconds)
                   if receipt['cache-control'] == 'no-store' else _expiry(receipt, seconds))
        return response.json(), dict(receipt, valid_until=expires.isoformat())

    def place(self, order, *, at, send_by=None):
        self._paper_order(order)
        if order.get('time_in_force') == 'FOK':
            remaining = (min(send_by, order['expires_at']) - stamp(now())).total_seconds() if send_by else 0
            if remaining <= 0:
                return dict(code='paper_evidence_expired_before_post', unsent=True)
            return self._post(order, tif='FOK', timeout=min(8, remaining))
        # The same ID from a production quote cannot authorize this request. Resolve
        # it again on Paper, on the saved market, using the Paper trading key.
        try:
            market = self.market(order['market_id'])
            response = self._request('GET', '/v3/catalog/events/' + str(UUID(market['eventId'])))
            response.raise_for_status()
            event = response.json()
            if (event.get('eventId') != market['eventId'] or event.get('status') != 'OPEN_PREGAME'
                    or market['status'] != 'OPEN'
                    or event['status'] != order['evidence_reference']['phase']
                    or market.get('fee') != order['evidence_reference']['fee_terms']
                    or not any(o['outcomeId'] == str(order['outcome_id']) for o in market['outcomes'])):
                return dict(code='paper_market_evidence_changed')
            cutoff_ms = min(int(order['expires_at'].timestamp() * 1000), int(market['startsTs']))
            ttl = cutoff_ms - max(time.time_ns() // 1_000_000, int(at.timestamp() * 1000))
            if ttl <= 0:
                return dict(code='paper_order_window_closed')
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            return dict(code='paper_market_preflight_unavailable')
        return self._post(order, tif='GTT', ttl=ttl)

    def _post(self, order, *, tif, ttl=None, timeout=8):
        body = dict(clientId=str(order['id']), outcomeId=str(order['outcome_id']),
                    price=format(order['limit_price'], 'f'), qty=order['native_quantity'], tif=tif)
        if ttl is not None:
            body['ttl'] = ttl
        try:
            response = self._request('POST', '/v3/orders', body=body, timeout=timeout)
            payload = response.json()
            if response.status_code == 201 and payload.get('clientId') == str(order['id']):
                return dict(order_id=UUID(payload['orderId']))
            if response.status_code in (400, 401, 403, 404, 409, 413, 422, 423, 429, 451):
                code = payload.get('code')
                if isinstance(code, str) and code.isascii() and code.replace('_', '').isalnum() and len(code) <= 80:
                    return dict(code=code)
                return dict(code='paper_request_rejected_' + str(response.status_code))
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            pass
        raise SubmissionUncertain('Novig Paper placement may have reached the exchange.')

    def _listing(self, path, **query):
        after = None
        for _ in range(20):
            request_query = dict(query, limit=100)
            if after is not None:
                request_query['after'] = after
            response = self._request('GET', path, query=request_query)
            response.raise_for_status()
            body = response.json()
            if (not isinstance(body, dict) or not isinstance(body.get('items'), list)
                    or any(not isinstance(item, dict) for item in body['items'])):
                raise ValueError('Novig Paper returned an invalid personal listing.')
            yield from body['items']
            cursor = body.get('next')
            if cursor is None:
                return
            if not isinstance(cursor, str) or not cursor or cursor == after:
                raise ValueError('Novig Paper returned an invalid listing cursor.')
            after = cursor
        raise ValueError('Novig Paper reconciliation needs a complete listing.')

    def read(self, order):
        self._paper_order(order)
        known_id = order['venue_order_id']
        if known_id:
            record = self.order_snapshot(known_id)
            if record is None:
                return None
        else:
            # clientId is for correlation. Check every status because the default
            # API listing only shows OPEN and a queued order can fill immediately.
            matches = {}
            for status in STATUSES:
                for item in self._listing('/v3/orders', outcome=str(order['outcome_id']), status=status):
                    if item.get('clientId') == str(order['id']):
                        matches[item['orderId']] = item
            if len(matches) > 1:
                raise ValueError('Several Novig Paper orders share the saved client ID.')
            if not matches:
                return None
            record = next(iter(matches.values()))
        fills = list(self._listing('/v3/portfolio/fills', order=str(UUID(record['orderId']))))
        return record, fills

    def order_snapshot(self, order_id):
        order_id = str(UUID(str(order_id)))
        response = self._request('GET', f'/v3/orders/{order_id}')
        if response.status_code == 404:
            return None
        response.raise_for_status()
        record = response.json()
        if not isinstance(record, dict) or record.get('orderId') != order_id:
            raise ValueError('Novig Paper returned a different order.')
        return record

    def wallet_transactions(self, *, starts_after, starts_before):
        return self._listing(f'/v3/account/subaccounts/{self.connection_id}/transactions',
                             startsAfter=starts_after, startsBefore=starts_before)
