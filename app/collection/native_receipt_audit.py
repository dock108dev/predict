"""Safe receipt projections at the native book parser and validator boundaries."""

from collections import Counter, defaultdict
from datetime import datetime, timezone
import re

from app.comparison.native_observation import PMUS_STREAM, STREAM_GAP, WITHDRAWALS, dashboard_http_clock
from app.storage.store import stamp


_SAFE = re.compile(r'[A-Za-z0-9_.:/-]{1,128}')
_PARSE_ERRORS = frozenset(('invalid_response', 'native_book_invalid'))
_SINGLE_BOOK = frozenset(('novig', 'kalshi', 'polymarket_us'))


def identifier(value):
    if value is not None and _SAFE.fullmatch(str(value)):
        return str(value)
    return None


def _timestamp(value):
    if isinstance(value, str) and len(value) <= 64:
        try:
            stamp(value)
            return value
        except (TypeError, ValueError, OverflowError):
            pass
    return None


def outcome(reason):
    if reason == 'stream_image_already_seen':
        return 'excluded'
    if reason in WITHDRAWALS:
        return 'withdrawn'
    if reason == STREAM_GAP:
        return 'rejected'
    return 'rejected' if reason else 'pending'


def observation_receipts(observations):
    grouped = defaultdict(dict)
    proofs = {}
    for cid, book in observations.items():
        receipts = book.get('receipts') or ()
        if empty := book.get('_audit_empty_book'):
            receipts = (empty, *receipts)
        for proof in receipts:
            receipt_id = proof.get('receipt_id')
            if not receipt_id or proof.get('source') == PMUS_STREAM:
                continue
            proofs[receipt_id] = proof
            grouped[receipt_id][cid] = book
    for receipt_id, books in grouped.items():
        pairs = list(books.items())
        first = pairs[0][1]
        proof = proofs[receipt_id]
        row = physical(first['venue'], proof, observations=pairs)
        if row and first['venue'] == 'kalshi':
            # A separate market-status response owns the halt. Preserve
            # the empty depth receipt without using it as a lifecycle clock.
            for item in row['items']:
                for target in item['destinations']:
                    if (books[target['offer_id']].get('_audit_empty_book') or {}).get('receipt_id') == receipt_id:
                        target.update(disposition='superseded', reason='empty_book_market_halted',
                                      last_stage='validation')
        if row and row['lane'] == 'http_fallback':
            # Count the physical response once, including refusals without
            # destinations. Only the local scheduler supplies these fields.
            cost = proof.get('_audit_book_cost', {})
            plan = first.get('_audit_poll_plan', {})
            for field in ('response_bytes', 'transfer_bytes'):
                if type(cost.get(field)) is int and cost[field] >= 0:
                    row[field] = cost[field]
            if cost.get('dispatch_consumer') in ('dashboard', 'checkpoint'):
                row['dispatch_consumer'] = cost['dispatch_consumer']
            for field in ('selection_reason', 'displaced_market', 'displaced_event'):
                if value := identifier(plan.get(field)):
                    row[field] = value
            for field in ('line_class', 'coverage_cohort', 'scheduled_start'):
                if field in plan:
                    row['scope'][field] = plan[field]
            if family := identifier((first.get('contract') or {}).get('family')):
                row['scope']['family'] = family
        yield row


def physical(source, proof, *, observations=(), reason=None, event=None, market=None):
    receipt_id = proof.get('receipt_id')
    if source not in _SINGLE_BOOK or not receipt_id:
        return None
    stream = proof.get('source') == PMUS_STREAM
    status = proof.get('status')
    has_response = status is not None or stream
    parse_eligible = status == 200 or stream
    batch = '_audit_members' in proof
    lane = 'stream' if stream else 'http_book'
    if source == 'polymarket_us' and not stream:
        lane = 'http_fallback'
    if batch:
        lane = 'http_book_batch'
    known_reason = identifier(reason or (observations[0][1].get('reason') if observations else None))
    selected = defaultdict(list)
    for cid, book in observations:
        if market_id := identifier(book.get('market_id')):
            selected[market_id].append((cid, book))
    if batch:
        members = proof['_audit_members']
        total = proof['_audit_member_count']
    elif parse_eligible and (selected or market) and (proof.get('sha256') or stream) and known_reason not in _PARSE_ERRORS:
        members = [market or next(iter(selected))]
        total = len(members)
    else:
        members, total = [], None
    repetition = Counter(members)
    items = []
    for index, key in enumerate(members):
        native_id = identifier(key)
        matching = selected[native_id]
        resolved_event = identifier(event or (matching[0][1].get('event_id') if matching else None))
        locator = native_id if native_id and repetition[key] == 1 else f'position:{index}'
        if not native_id or repetition[key] > 1:
            item = dict(disposition='rejected', reason='duplicate_market' if native_id else 'market_identity_invalid')
        elif not matching:
            item = dict(disposition='pending', reason='awaiting_book_use') if stream and not reason else dict(
                        disposition=outcome(reason) if reason else 'unmatched', reason=reason or 'market_not_selected')
        else:
            states = [outcome(book.get('reason')) for _, book in matching]
            item = dict(disposition=states[0] if len(set(states)) == 1 else 'mixed',
                        reason=matching[0][1].get('reason') if len(set(states)) == 1 else 'mixed_outcomes')
        items.append(dict(locator=locator, game_id=resolved_event, last_stage='validation', **item,
            destinations=[dict(kind='offer', offer_id=cid, market_id=native_id,
                               side=identifier(book.get('native_side')), outcome_id=identifier(book.get('outcome_id')),
                               disposition=outcome(book.get('reason')), reason=identifier(book.get('reason')))
                          for cid, book in matching]))
        if lane == 'http_fallback':
            for target, (_, book) in zip(items[-1]['destinations'], matching, strict=True):
                top = (book.get('levels') or [{}])[0]
                target.update(ask=identifier(top.get('price')), quantity=identifier(top.get('quantity')),
                              complete=book.get('complete') is True, source_at=_timestamp(book.get('source_at')))
    states = {item['disposition'] for item in items}
    if not parse_eligible:
        parsed = 'not_parsed'
    elif known_reason in _PARSE_ERRORS and not items:
        parsed = 'rejected'
    elif total == 0:
        parsed = 'valid_empty'
    elif len(states) > 1 or 'mixed' in states:
        parsed = 'mixed'
    elif states == {'rejected'} or known_reason in _PARSE_ERRORS:
        parsed = 'rejected'
    else:
        parsed = 'accepted' if total is not None else 'unknown'
    scope = {name: value for name, raw in (
        ('market', market or proof.get('market_slug') or (next(iter(selected)) if len(selected) == 1 else None)),
        ('game', event),
        ('subscription', proof.get('subscription_id')),
        ('connection', proof.get('connection_id')),
        ('sequence', proof.get('sequence')),
    ) if (value := identifier(raw))}
    if batch:
        scope['requested_markets'] = sorted(selected)[:256]
        scope['missing_markets'] = sorted(set(selected).difference(members))[:256]
    details = {}
    if batch or lane == 'http_fallback':
        details['requested_at'] = _timestamp(proof.get('requested_at'))
    if lane == 'http_fallback':
        headers = proof.get('headers') or {}
        if headers.get('date'):
            try:
                origin = dashboard_http_clock(dict(venue=source, receipts=[proof]))
                if origin is not None:
                    details['http_origin_at'] = datetime.fromtimestamp(float(origin), timezone.utc).isoformat()
            except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError, OSError):
                pass
    return dict(receipt_id=receipt_id, source=source, lane=lane, received_at=proof['received_at'], **details,
                attempt_id=receipt_id.split(':', 1)[1], pull_id=proof.get('subscription_id') or receipt_id,
                scope=scope, digest=proof.get('sha256'), http_status=proof.get('status'),
                parse_disposition=parsed, parse_reason=known_reason, item_count=total,
                transport_disposition='received' if has_response else 'response_unavailable',
                retention=dict(state='body_unavailable', reason='native_raw_body_not_retained'),
                pending_owner='native_book_publication' if 'pending' in states else None, items=items)


class PollResults:
    """Close a physical HTTP response once, across all its publication batches."""

    def __init__(self):
        self.rows = []
        self.destinations = {}
        self.committed = {}
        self.outcomes = {}

    def collect(self, row):
        self.rows.append(row)
        for item in row['items']:
            for target in item['destinations']:
                self.destinations[target['offer_id']] = target

    def skipped(self, key, disposition, reason):
        self.outcomes.setdefault(key, dict(disposition=disposition, reason=reason))
        target = self.destinations.get(key)
        if target and target['disposition'] in ('pending', 'withdrawn'):
            target.update(disposition=disposition, reason=reason, last_stage='selection')

    def finish(self, reason, *, stage='publication'):
        for row in self.rows:
            row.pop('pending_owner', None)
            for item in row['items']:
                sides = item['destinations']
                for target in sides:
                    key = row['receipt_id'], target['offer_id']
                    if result := self.committed.get(key):
                        target.update(result)
                    elif target['disposition'] in ('pending', 'withdrawn'):
                        outcome = self.outcomes.get(key[1], {})
                        if outcome.get("disposition") in ("deferred", "rejected", "superseded"):
                            target.update(last_stage=stage)
                            target.update(outcome)
                        else:
                            target.update(disposition='interrupted', reason=reason, last_stage=stage)
                if sides:
                    states = {target['disposition'] for target in sides}
                    reasons = {target['reason'] for target in sides}
                    stages = {target.get('last_stage', 'validation') for target in sides}
                    item.update(disposition=next(iter(states)) if len(states) == 1 else 'mixed',
                                reason=next(iter(reasons)) if len(reasons) == 1 else 'mixed_outcomes',
                                last_stage=next(iter(stages)) if len(stages) == 1 else 'mixed')
            if row['items']:
                states = {item['disposition'] for item in row['items']}
                stages = {item['last_stage'] for item in row['items']}
                row.update(admission_disposition=next(iter(states)) if len(states) == 1 else 'mixed',
                           last_stage=next(iter(stages)) if len(stages) == 1 else 'mixed')
            yield row
