"""Bounded signed pregame stream research. REST remains quote authority.

This module never imports a publication or Paper writer. Supply exact linked main
market subjects retained from the current catalog, rather than discovering and
silently substituting instruments during a comparison.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, OrderedDict, deque
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import re
import time
from urllib.parse import quote, urlencode

import httpx

from app.collection.novig_v3_stream import StreamSession, _orders, load_read_key, signed_headers
from app.storage.store import hashed, stamp

HOST = 'https://api.novig.com'
MAX_SUBJECTS = 12
MAX_BODY = 1_000_000
DEPTH = 20


def subject_identity(subject):
    event, market = subject['event'], subject['market']
    ids = [item['outcomeId'] for item in market['outcomes']]
    if (subject.get('linked') is not True or subject.get('main') is not True
            or event['status'] != 'OPEN_PREGAME' or market['status'] != 'OPEN'
            or market['eventId'] != event['eventId'] or market['startsTs'] != event['startsTs']
            or market.get('period', 'full_game') != 'full_game'
            or market['marketType'] not in ('MONEY', 'SPREAD', 'TOTAL')
            or len(ids) != 2 or len(set(ids)) != 2
            or any(not isinstance(oid, str) or not oid for oid in ids)
            or type(event['startsTs']) is not int):
        raise ValueError('novig_shadow_exact_pregame_subject_required')
    return dict(event_id=event['eventId'], market_id=market['marketId'],
                starts_ts=event['startsTs'], phase=event['status'],
                family=market['marketType'], line=market.get('strike'),
                outcomes=ids, period=market.get('period', 'full_game'),
                fee=deepcopy(market.get('fee')), voids=deepcopy(market.get('voids')))


def _ladder(orders):
    """Keep the same 20 whole price levels as REST, preserving maker order."""
    prices = []
    result = []
    for item in orders:
        price = Decimal(item['price'])
        if price not in prices:
            if len(prices) == DEPTH:
                break
            prices.append(price)
        result.append(dict(orderId=item['orderId'], price=str(price.normalize()), qty=item['qty']))
    return result


def _image(identity, orders):
    if not set(orders) <= set(identity['outcomes']):
        raise ValueError('novig_shadow_outcome_conflict')
    ladders = {oid: _ladder(orders.get(oid, [])) for oid in identity['outcomes']}
    asks = {}
    for oid in identity['outcomes']:
        other = next(value for value in identity['outcomes'] if value != oid)
        ladder = ladders[other]
        asks[oid] = dict(top_ask=str((1 - Decimal(ladder[0]['price'])).normalize()) if ladder else None,
                         executable_depth=[dict(price=str((1 - Decimal(row['price'])).normalize()),
                                                qty=row['qty'], maker=row['orderId']) for row in ladder])
    return dict(identity=deepcopy(identity), outcomes=asks)


class PregameShadow:
    """Observe exact same-connection sequences without granting execution rights."""
    quote_authority = 'REST'
    executable_authority = False

    def __init__(self, subjects, *, clock=None, monotonic=time.monotonic):
        if not isinstance(subjects, list) or not 0 < len(subjects) <= MAX_SUBJECTS:
            raise ValueError('novig_shadow_subscription_bound')
        pairs = [(subject_identity(subject), deepcopy(subject)) for subject in subjects]
        self.subjects = {identity['market_id']: subject for identity, subject in pairs}
        self.identities = {identity['market_id']: identity for identity, _ in pairs}
        if len(self.subjects) != len(subjects):
            raise ValueError('novig_shadow_duplicate_market')
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.monotonic = monotonic
        self.counts = Counter({key: 0 for key in (
            'exact_comparisons', 'comparable_mismatches', 'intervening_sequence_changes',
            'missing_coverage', 'gap_events', 'gap_recoveries', 'depth_depletions',
            'reconnects', 'reconnect_recoveries', 'lifecycle_resets', 'heartbeats')})
        self.history = OrderedDict()
        self.history_bytes = 0
        self.pending = set()
        self.blocked_phase = set()
        self.removed = set()
        self.recovery_floor = {}
        self.recovery_reason = {}
        self.latency_ms = {key: deque(maxlen=4096) for key in ('stream_receipt_to_ready', 'rest_receipt_to_ready')}
        self.witnesses = deque(maxlen=128)
        self.session = None
        self.reconnect()

    def reconnect(self):
        if self.session is not None:
            self.session.disconnect()
            self.counts['reconnects'] += 1
        self.session = StreamSession({mid: value['event_id'] for mid, value in self.identities.items()})
        # A sequence from a previous connection is never compared to this one.
        self.history.clear()
        self.history_bytes = 0
        self.pending = set(self.identities)
        self.recovery_floor = {}
        self.recovery_reason = {mid: 'reconnect' for mid in self.identities} if self.counts['reconnects'] else {}
        self.blocked_phase.clear()
        self.removed.clear()

    def _await_snapshot(self, mid):
        self.pending.add(mid)
        # A recovery snapshot may reuse a sequence from before the break.
        for key in [key for key in self.history if key[1] == mid]:
            _, size = self.history.pop(key)
            self.history_bytes -= size

    def _retain(self, mid, image, received_at, ready_at):
        owner = self.session.markets[mid]
        key = self.session.generation, mid, owner.book_seq
        value = dict(image=image, received_at=received_at, ready_at=ready_at,
                     source_at=owner.book_source_at)
        size = len(json.dumps(value).encode())
        if size > MAX_BODY:
            owner.revoke('novig_shadow_image_bound')
            self._await_snapshot(mid)
            return
        if key in self.history:
            self.history_bytes -= self.history.pop(key)[1]
        self.history[key] = value, size
        self.history_bytes += size
        while len(self.history) > 96 or self.history_bytes > 4 * MAX_BODY:
            _, (_, old_size) = self.history.popitem(last=False)
            self.history_bytes -= old_size

    def apply(self, frame, received_at):
        if not isinstance(frame, dict):
            self.session.disconnect()
            raise ValueError('novig_stream_invalid_frame')
        kind = 'snapshot' if 'snapshot' in frame else 'delta' if 'delta' in frame else None
        if kind is None:
            if frame.get('error'):
                self.session.disconnect()
                raise ValueError('novig_stream_provider_error')
            removed = frame.get('unsubscribed', {}).get('markets', {})
            for mid in removed:
                if mid in self.session.markets:
                    self.session.markets[mid].revoke('novig_stream_unsubscribed')
                    self.removed.add(mid)
            # Acks and transport heartbeats do not advance book_at or seq.
            self.counts['heartbeats'] += 1
            return []
        changed = frame[kind]
        if not isinstance(changed, dict) or not changed or not set(changed) <= self.identities.keys():
            self.session.disconnect()
            raise ValueError('novig_stream_subject_conflict')
        ts = frame.get('ts')
        if type(ts) is not int or not 0 <= stamp(received_at).timestamp() - ts / 1000 <= 15:
            self.session.disconnect()
            raise ValueError('novig_stream_clock_invalid')
        # Discard pending deltas rather than pretending they restore continuity.
        # A bound authoritative snapshot covers them, or the next gap repeats.
        filtered = {mid: value for mid, value in changed.items()
                    if mid not in self.removed and (kind == 'snapshot' or mid not in self.pending)}
        for mid, value in changed.items():
            if kind == 'delta' and mid in self.pending:
                floors = self.recovery_floor.setdefault(mid, {})
                for channel in ('book', 'lifecycle'):
                    sequence = (value.get(channel) or {}).get('seq')
                    if type(sequence) is int:
                        floors[channel] = max(floors.get(channel, 0), sequence)
        if kind == 'snapshot':
            for mid in list(filtered):
                floors = self.recovery_floor.get(mid, {})
                if any(type((filtered[mid].get(channel) or {}).get('seq')) is not int
                       or filtered[mid][channel]['seq'] < floor for channel, floor in floors.items()):
                    filtered.pop(mid)
        if not filtered:
            return sorted(self.pending - self.removed)
        try:
            self.session.apply({kind: filtered, **({'nonce': frame['nonce']} if 'nonce' in frame else {})}, received_at)
        except (ValueError, KeyError, TypeError, ArithmeticError):
            self.counts['gap_events'] += len(filtered)
            for mid, value in filtered.items():
                self._await_snapshot(mid)
                self.recovery_reason[mid] = 'gap'
                self.recovery_floor[mid] = {channel: value[channel]['seq'] for channel in ('book', 'lifecycle')
                                           if isinstance(value.get(channel), dict) and type(value[channel].get('seq')) is int}
            return sorted(self.pending - self.removed)
        for mid, value in filtered.items():
            owner = self.session.markets[mid]
            lifecycle = value.get('lifecycle') or {}
            if any(change['kind'] in ('START', 'GOLIVE', 'UNLIVE', 'END', 'CLOSE', 'GRADE')
                   for change in lifecycle.get('deltas', [])):
                self.blocked_phase.add(mid)
                owner.revoke('novig_shadow_phase_requires_catalog_refresh')
                self.counts['lifecycle_resets'] += 1
            if mid in self.blocked_phase:
                continue
            if owner.gap == 'novig_tracked_depth_depleted':
                self.counts['depth_depletions'] += 1
                self._await_snapshot(mid)
                self.recovery_reason[mid] = 'depth'
                self.recovery_floor[mid] = {'book': owner.book_seq}
            if owner.orders is None or owner.status != 'OPEN':
                continue
            if kind == 'snapshot' and 'book' in value and mid in self.pending:
                self.pending.remove(mid)
                reason = self.recovery_reason.pop(mid, None)
                self.recovery_floor.pop(mid, None)
                if reason == 'reconnect':
                    self.counts['reconnect_recoveries'] += 1
                elif reason in ('gap', 'depth'):
                    self.counts['gap_recoveries'] += 1
            if 'book' in value:
                owner.book_source_at = datetime.fromtimestamp(ts / 1000, timezone.utc).isoformat()
            identity = self.identities[mid]
            if self.clock().timestamp() * 1000 >= identity['starts_ts']:
                owner.revoke('novig_shadow_kickoff_reached')
                self.blocked_phase.add(mid)
                continue
            if 'book' in value:
                try:
                    image = _image(identity, owner.orders)
                except ValueError:
                    owner.revoke('novig_shadow_outcome_conflict')
                    self._await_snapshot(mid)
                    continue
                self._retain(mid, image, received_at, self.clock().isoformat())
                self.latency_ms['stream_receipt_to_ready'].append(max(0, (self.clock() - stamp(received_at)).total_seconds() * 1000))
        return sorted(self.pending - self.removed - self.blocked_phase)

    def compare_rest(self, mid, book, event, market, *, generation, received_at, ready_at=None):
        result = dict(market_id=mid, generation=generation, sequence=book.get('seq'),
                      rest_received_at=received_at, quote_authority='REST', executable_authority=False)
        try:
            identity = subject_identity(dict(linked=True, main=True, event=event, market=market))
            if (mid not in self.identities or identity != self.identities[mid] or book['marketId'] != mid
                    or generation != self.session.generation or mid in self.blocked_phase or mid in self.removed):
                raise ValueError('novig_shadow_identity_phase_or_generation_changed')
            if not self.session.connected:
                raise ValueError('novig_shadow_stream_disconnected')
            if mid in self.pending:
                raise ValueError('novig_shadow_awaiting_snapshot')
            if type(book['seq']) is not int or book['seq'] < 0:
                raise ValueError('novig_invalid_sequence')
            normalized = _orders(book['orders'], snapshot=True)
            rest = _image(identity, normalized)
            key = generation, mid, book['seq']
            saved = self.history.get(key)
            if saved is None:
                current = self.session.markets[mid].book_seq
                reason = ('intervening_sequence_changes' if current is not None and current != book['seq']
                          else 'missing_coverage')
                self.counts[reason] += 1
                result.update(result=reason, stream_sequence=current)
            else:
                previous = saved[0]
                equal = rest == previous['image']
                category = 'exact_comparisons' if equal else 'comparable_mismatches'
                self.counts[category] += 1
                result.update(result=category, stream_received_at=previous['received_at'],
                              stream_ready_at=previous['ready_at'], stream_source_at=previous['source_at'],
                              stream_sha256=hashed(previous['image']), rest_sha256=hashed(rest),
                              rest_ready_at=ready_at or self.clock().isoformat())
        except (KeyError, ValueError, TypeError, ArithmeticError) as error:
            self.counts['missing_coverage'] += 1
            result.update(result='missing_coverage', reason=str(error) if isinstance(error, ValueError) else 'novig_shadow_invalid_rest')
        self.latency_ms['rest_receipt_to_ready'].append(max(0, (self.clock() - stamp(received_at)).total_seconds() * 1000))
        self.witnesses.append(result)
        return result

    def refresh_catalog(self, mid, event, market):
        """A phase/lock reset needs exact pregame metadata and a new image."""
        try:
            identity = subject_identity(dict(linked=True, main=True, event=event, market=market))
        except (KeyError, ValueError, TypeError, ArithmeticError):
            return False
        if identity != self.identities[mid] or self.clock().timestamp() * 1000 >= identity['starts_ts']:
            return False
        if mid in self.blocked_phase:
            self.blocked_phase.remove(mid)
            self._await_snapshot(mid)
            self.recovery_reason[mid] = 'phase'
            # A new snapshot is required even when its numeric seq is unchanged.
            self.session.markets[mid].revoke('novig_shadow_reset_snapshot_required')
        return True

    def report(self):
        return dict(version='novig-pregame-stream-shadow-1', quote_authority=self.quote_authority,
                    executable_authority=False, counts=dict(self.counts),
                    subjects=list(self.identities.values()), witnesses=list(self.witnesses),
                    latency_ms={key: list(values) for key, values in self.latency_ms.items()},
                    recommendation='Keep REST authority; signed live qualification and a real reconnect witness are required.')


class ReadBudget:
    """Local share of a witnessed provider bucket, with no assumed tier limits."""
    def __init__(self, capacity, refill, *, monotonic=time.monotonic):
        if not 0 < capacity <= 1_000_000 or not 0 < refill <= 1_000_000:
            raise ValueError('novig_shadow_limits_unqualified')
        self.capacity, self.refill = float(capacity), float(refill)
        self.tokens = 0.0  # The shared subaccount may have spent its entire burst.
        self.monotonic = monotonic
        self.at = monotonic()
        self.lock = asyncio.Lock()

    async def take(self, cost):
        cost = float(cost)
        if not 0 < cost <= self.capacity:
            raise ValueError('novig_shadow_request_exceeds_bucket')
        async with self.lock:
            now = self.monotonic()
            self.tokens = min(self.capacity, self.tokens + max(0, now - self.at) * self.refill)
            self.at = now
            if self.tokens < cost:
                await asyncio.sleep((cost - self.tokens) / self.refill)
                self.at = self.monotonic()
                self.tokens = cost
            self.tokens -= cost


def limit_budgets(limits):
    """Fail closed if the installed provider limits schema is not witnessed here."""
    try:
        maximum = limits['maxWatchedMarkets']
        if type(maximum) is not int or maximum < 1 or limits['stream']['capacity'] < 32:
            raise ValueError()
        # Use only a tenth of reported refill; all keys share the subaccount.
        result = {name: ReadBudget(limits[name]['capacity'], Decimal(str(limits[name]['refillPerSec'])) / 10)
                  for name in ('read', 'stream')}
        return maximum, result
    except (KeyError, ValueError, TypeError, ArithmeticError):
        raise ValueError('novig_shadow_limits_unqualified') from None


async def run_shadow(subjects, *, duration=60, key=None, transport=None, connect_factory=None, allowed=None):
    """Run bounded direct subscriptions and signed REST comparisons; no writes.

    The caller can bind ``allowed`` to Collection Stop/source-pause state. It is
    checked before every provider request and stream frame. The CLI does this
    through a read-only database query using the ordinary secret configuration.
    """
    from websockets.asyncio.client import connect
    from websockets.exceptions import WebSocketException
    if not 0 < duration <= 1800:
        raise ValueError('novig_stream_duration_bound')
    if allowed is None:
        raise ValueError('novig_shadow_collection_guard_required')
    shadow = PregameShadow(subjects)
    key = key or load_read_key()
    budget = None
    limits = None
    attempts = 0
    deadline = time.monotonic() + duration
    now = lambda: datetime.now(timezone.utc).isoformat()

    async def guard():
        if not await asyncio.to_thread(allowed):
            raise ValueError('novig_collection_stopped')

    async with httpx.AsyncClient(transport=transport, timeout=8, follow_redirects=False) as client:
        async def read(path, **params):
            await guard()
            if budget and path != '/v3/limits':
                await budget['read'].take(1)
            await guard()
            query = urlencode(sorted(params.items()), quote_via=quote)
            headers = signed_headers(*key, 'GET', path, query, timestamp_ms=time.time_ns() // 1_000_000)
            async with client.stream('GET', HOST + path + ('?' + query if query else ''), headers=headers) as response:
                if response.status_code == 429:
                    # Stop this bounded capture; never retry ahead of Retry-After.
                    raise ValueError('novig_shadow_provider_rate_limited')
                if response.is_error:
                    await response.aread()
                    try:
                        code = response.json().get('code', 'UNCLASSIFIED')
                    except (ValueError, AttributeError):
                        code = 'UNCLASSIFIED'
                    code = code if isinstance(code, str) and re.fullmatch('[A-Z_]{1,80}', code) else 'UNCLASSIFIED'
                    raise ValueError(f'novig_shadow_provider_{response.status_code}_{code}')
                if response.headers.get('age', '0') != '0':
                    raise ValueError('novig_shadow_signed_response_cached')
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw) > MAX_BODY:
                        raise ValueError('novig_shadow_body_bound')
                at = now()
            return json.loads(raw), at

        limits, _ = await read('/v3/limits')
        maximum, budget = limit_budgets(limits)
        if len(subjects) > maximum:
            raise ValueError('novig_shadow_provider_subscription_bound')

        async def rest_loop():
            while time.monotonic() < deadline:
                for mid, identity in shadow.identities.items():
                    generation = shadow.session.generation
                    event, _ = await read('/v3/catalog/events/' + quote(identity['event_id'], safe=''))
                    market, _ = await read('/v3/catalog/markets/' + quote(mid, safe=''))
                    locks, _ = await read('/v3/exchange/locks', event=identity['event_id'])
                    if (identity['event_id'] in locks['eventIds'] or mid in locks['marketIds']):
                        shadow.session.markets[mid].revoke('novig_shadow_provider_locked')
                        shadow.blocked_phase.add(mid)
                        shadow.counts['missing_coverage'] += 1
                        shadow.witnesses.append(dict(result='missing_coverage', reason='novig_shadow_provider_locked', market_id=mid))
                        continue
                    shadow.refresh_catalog(mid, event, market)
                    book, received = await read('/v3/catalog/markets/' + quote(mid, safe='') + '/book', depth=DEPTH)
                    shadow.compare_rest(mid, book, event, market, generation=generation, received_at=received)
                await asyncio.sleep(2)

        async def stream_loop():
            nonlocal attempts
            while attempts < 3 and time.monotonic() < deadline:
                await guard()
                if attempts:
                    shadow.reconnect()
                attempts += 1
                nonce = 1
                pending_requests = {}
                await budget['stream'].take(32)
                await guard()
                headers = signed_headers(*key, 'GET', '/v3/ws', timestamp_ms=time.time_ns() // 1_000_000)
                try:
                    async with (connect_factory or connect)('wss://api.novig.com/v3/ws', additional_headers=headers,
                            open_timeout=8, close_timeout=2, max_size=MAX_BODY, max_queue=16,
                            ping_interval=15, ping_timeout=15) as ws:
                        async def send(kind, mids):
                            # Provider caps subscribe/snapshot cost at capacity;
                            # an above-cap request must wait for a full bucket.
                            await budget['stream'].take(min(16 * len(mids), budget['stream'].capacity))
                            await guard()
                            await ws.send(json.dumps(dict(nonce=nonce, **{kind: dict(markets={mid:'book' for mid in mids}, depth=DEPTH)})))
                        await send('subscribe', list(shadow.identities))
                        pending_requests.update({mid: (nonce,time.monotonic()) for mid in shadow.identities})
                        while time.monotonic() < deadline:
                            await guard()
                            try:
                                raw = await asyncio.wait_for(ws.recv(), timeout=1)
                            except TimeoutError:
                                raw = None
                            if raw is not None:
                                received_at = now()
                                if not isinstance(raw, str) or len(raw.encode()) > MAX_BODY:
                                    raise ValueError('novig_shadow_frame_bound')
                                shadow.apply(json.loads(raw), received_at)
                            request = sorted(shadow.pending - shadow.removed - shadow.blocked_phase)
                            completed = set(shadow.identities) - shadow.pending
                            for mid in completed:
                                pending_requests.pop(mid, None)
                            needed = [mid for mid in request if mid not in pending_requests
                                      or time.monotonic() - pending_requests[mid][1] >= 5]
                            if needed:
                                nonce += 1
                                await send('snapshot', needed)
                                pending_requests.update({mid:(nonce,time.monotonic()) for mid in needed})
                except (OSError, WebSocketException):
                    shadow.session.disconnect()
                    shadow.witnesses.append(dict(result='transport_disconnected', attempt=attempts, at=now()))
                    if attempts < 3:
                        await asyncio.sleep(min(2 ** attempts, 8))
                finally:
                    shadow.session.disconnect()

        try:
            async with asyncio.timeout(max(0.001, deadline - time.monotonic())):
                async with asyncio.TaskGroup() as tasks:
                    tasks.create_task(rest_loop())
                    tasks.create_task(stream_loop())
        except TimeoutError:
            pass
        except ExceptionGroup as error:
            leaves = list(error.exceptions)
            while leaves and isinstance(leaves[0], ExceptionGroup):
                leaves = list(leaves[0].exceptions)
            cause = leaves[0] if leaves else error
            shadow.witnesses.append(dict(result='blocked', reason=str(cause) if isinstance(cause, ValueError) else type(cause).__name__))
        finally:
            shadow.session.disconnect()
    blocked = next((item for item in reversed(shadow.witnesses) if item['result'] == 'blocked'), None)
    return dict(shadow.report(), limits=limits, connection_attempts=attempts,
                state='blocked' if blocked else 'complete', reason=blocked['reason'] if blocked else None)


def collection_allowed():
    from app.collection.current_policy import source_paused
    from app.storage.store import connect
    with connect() as db, db.transaction():
        db.execute('SET TRANSACTION READ ONLY')
        db.execute("SET LOCAL statement_timeout='3s'")
        row = db.execute('SELECT global_stopped, paused_sources FROM data_runtime WHERE singleton').fetchone()
    return bool(row and not row['global_stopped'] and not source_paused('novig', row['paused_sources']))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--subjects', required=True, type=Path)
    parser.add_argument('--seconds', type=int, default=60)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    subjects = json.loads(args.subjects.read_text())
    try:
        result = asyncio.run(run_shadow(subjects, duration=args.seconds, allowed=collection_allowed))
    except (ValueError, httpx.HTTPError, OSError, ExceptionGroup) as error:
        result = dict(version='novig-pregame-stream-shadow-1', quote_authority='REST', executable_authority=False,
                      state='blocked', reason=str(error) if isinstance(error, ValueError) else type(error).__name__,
                      live_claims_verified=False)
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(dict(state=result.get('state', 'complete'), quote_authority='REST', output=str(args.output))))


if __name__ == '__main__':
    main()
