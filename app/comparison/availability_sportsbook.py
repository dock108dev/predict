"""Reprice a committed detection using only its two independent fresh receipts."""
from dataclasses import replace
from fractions import Fraction

from app.collection.native_trading_identity import link
from app.collection.sportsgameodds_adapter import matches_single_event
from app.collection.sportsgameodds_current_rows import event_record
from app.normalization.college_registry import sgo_registry
from app.storage import native_trading
from app.storage.availability import WINDOW
from app.storage.sgo_schedule_review import canonical_roles
from app.storage.sportsgameodds_reference import prepare_page
from app.storage.store import stamp
from . import availability_result, main_first
from .current_pregame import BEST_BOOKS, reference_key
from .game_phase import scheduled_phase
from .pregame_reference import target


def _occurrence(original, page, at):
    """Recheck both ordered teams and the schedule even when the event ID matches."""
    old = original['game_link']
    if old.get('status') != 'matched' or not matches_single_event(page, old['sgo_event_id']):
        return None
    raw = page.events[0]
    event = event_record(raw, page.receipt_sha256, page.received_at, sgo_registry())
    if (raw['phase'] != 'pregame' or raw['status'].get('finalized') is True
            or scheduled_phase(event, at)['state'] != 'scheduled'):
        raise ValueError('event_unavailable')
    _, _, event['home'], event['away'] = canonical_roles(
        event['id'], (event['competition'], stamp(event['scheduled_start']), event['home'], event['away']), at=at)
    anchor = dict(event=event, canonical_game_id=old['canonical_game_id'])
    game = link(original['record']['event'], [anchor], prior=old)
    if (game['status'] == 'matched' and game['roles'] == old['roles']
            and all(stamp(game[k]) == stamp(old[k]) for k in ('native_start', 'sgo_start'))):
        return game
    return None


def _quotes(record, page):
    """Keep only the exact partition, including missing or unusable opposing prices."""
    if record['market_identity'].get('period') != 'full_game':
        raise ValueError('reference_period_unverified')
    family, _, line = reference_key(record)
    event = page.events[0]
    for q in page.quotes:
        if (q['event_id'] != event['event_id'] or q['league'] != event['league']
                or q['venue'] not in BEST_BOOKS or q['market'] != family
                or q['period'] != 'game' or q['phase'] != 'pregame' or q.get('partition') == 'three_way'):
            continue
        try:
            strike = target(family, q['side'], q['line'])
        except (ValueError, ArithmeticError, TypeError):
            continue
        if strike == line:
            if stamp(q['received_at']) != stamp(page.received_at):
                raise ValueError('sportsbook_invalid_receipt')
            yield q


def _price_change(before, after):
    def pairs(ref):
        return {(q['venue'], q['side']): Fraction(q['price_american'])
                for q in ref.get('required_input_prices', ())}
    old, new = pairs(before), pairs(after)
    if not old:
        return None
    if old.keys() != new.keys():
        return 'coverage_changed'
    return 'unchanged' if old == new else 'changed'


def verify(original, page, *, trigger_at, at, evidence=None):
    """A provider update may be old. The GET and every receipt must be fresh."""
    result = dict(evidence or {}, status='unverified', reference=None, price_change=None)
    if (page is None or result.get('reason') or result.get('http_status', 200) != 200
            or (evidence or {}).get('status', 'received') != 'received'):
        return dict(result, reason=result.get('reason') or 'sportsbook_unverified')
    try:
        identity = dict(requested_at=page.request_started_at, received_at=page.received_at,
                        receipt_sha256=page.receipt_sha256, event_id=original['game_link']['sgo_event_id'])
        if page.attempt_id:
            identity['request_id'] = page.attempt_id
        if any(not v or result.get(k, v) != v for k, v in identity.items()):
            return dict(result, reason='sportsbook_invalid_receipt')
        result.update(identity)
        if stamp(page.request_started_at) <= trigger_at:
            return dict(result, reason='sportsbook_pre_trigger')
        if not stamp(page.request_started_at) <= stamp(page.received_at) <= at:
            return dict(result, reason='sportsbook_invalid_receipt')
        game = _occurrence(original, page, at)
        if not game:
            return dict(result, reason='occurrence_changed')
        quotes = tuple(_quotes(original['record'], page))
        if not quotes:
            return dict(result, reason='reference_line_missing')
        rows = prepare_page(replace(page, quotes=quotes))
        ref, _, reason = native_trading.reference(original['record'], game, rows, at=at)
        if not ref:
            return dict(result, reason=reason, attempted_prices=list(quotes))
        if original.get('paper_policy') == main_first.POLICY:
            inputs = native_trading.reference_inputs(game['sgo_event_id'], prepare_page(page), at,
                                                     kickoff=stamp(game['sgo_start']))
            try:
                current = main_first.classify(original['record'], ref, inputs, at)
            except ValueError as error:
                return dict(result, reason=str(error))
            result['classification'] = current
            if any(current[k] != original['classification'][k] for k in ('role', 'anchor', 'strike')):
                return dict(result, reason='classification_changed')
        change = _price_change(original['reference'], ref)
        if stamp(page.received_at) > trigger_at + WINDOW:
            return dict(result, status='late', reason='sportsbook_late', reference=ref, price_change=change)
        return dict(result, status='confirmed', reason='confirmed', reference=ref, price_change=change)
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError) as exc:
        # Never copy malformed provider content into diagnostics.
        reason = str(exc) if str(exc) in (
            'event_unavailable', 'reference_period_unverified', 'reference_outcome_identity_conflict',
            'reference_scoring_scope_conflict') else 'sportsbook_invalid_receipt'
        return dict(result, reason=reason)


def exchange_result(original, book, *, trigger_at, at):
    """Record price and $25 capacity without requiring an EV calculation."""
    result = availability_result.assess(original, book, None, trigger_at=trigger_at, at=at)
    result['book'] = book
    result['flags'] = [flag for flag in result['flags']
                       if flag not in ('reference_missing', 'depth_reference_unavailable')]
    if result['price_available'] and result['sufficient_depth']:
        result.update(disposition='confirmed', reason='confirmed')
        result['liquidity'].update(status='full_size', reason=None)
    return result


def combine(original, exchange, sportsbook, *, trigger_at, at):
    """Keep each verdict, including a decline when the other check is missing."""
    ref = sportsbook.get('reference') if sportsbook.get('status') == 'confirmed' else None
    if not sportsbook.get('timely', True):
        ref, reason = None, 'sportsbook_late'
    elif not ref:
        reason = sportsbook.get('reason') or 'sportsbook_unverified'
    elif not exchange.get('timely', True):
        reason = 'exchange_late'
    elif exchange.get('disposition') not in ('confirmed', 'price_moved', 'insufficient_depth'):
        reason = exchange.get('reason') or 'exchange_unverified'
    else:
        reason = None
    if reason:
        flags = list(dict.fromkeys([*exchange.get('flags', []), reason]))
        facts = {k: exchange.get(k) for k in ('book', 'price_available', 'sufficient_depth',
                                               'liquidity', 'original_fair_ev')}
        result = dict(facts, disposition='inconclusive', reason=reason, flags=flags, reference=ref,
                      edge_survives=None)
    else:
        result = availability_result.assess(original, exchange['book'], ref, trigger_at=trigger_at, at=at,
                                             round_ev=True)
    return dict(result, exchange=exchange, sportsbook=sportsbook, requests=exchange.get('requests', []))
