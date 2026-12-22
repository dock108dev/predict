"""Read-only, bounded operator report over the committed Predict evidence owners."""

from argparse import ArgumentParser
from collections import Counter
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from statistics import median
from time import monotonic
import json
import math
import re
import sqlite3

from psycopg import Error

from app.collection.current_policy import SPORTS
from app.collection.original_receipts import PROTECTED_DIRECTORY, directory, readonly
from app.comparison.cashflows import exact_wire
from app.comparison import net_win
from app.comparison.experiment_depth_execution import evaluate_at_stake
from app.comparison.snapshot_fee_outcome import VENUES
from app.storage.acquisition_snapshot import pull_failure_reason
from app.storage.store import connect, stamp
from .admin_database import inspection
from .paper_t10_api import TRACE_COLUMNS, TRACE_JOINS, project_trace
from .prepared_views import PreparedViews, _read_json

VERSION = 'predict-data-flow-audit-1'
MAX_ROWS = 50
MAX_PAGE = 20
MAX_WINDOW = timedelta(hours=24)
MAX_BYTES = 512 * 1024
_ID = re.compile(r'[a-zA-Z0-9_.:-]{1,128}')
_HASH = re.compile(r'[a-f0-9]{64}')


@dataclass(frozen=True)
class Scope:
    start: datetime
    end: datetime
    source: str | None = None
    league: str | None = None
    game: str | None = None
    offer: str | None = None
    page: int = 1
    limit: int = 25

    def __post_init__(self):
        if self.start.utcoffset() is None or self.end.utcoffset() is None:
            raise ValueError('Start and end need time zones.')
        if not timedelta(0) < self.end - self.start <= MAX_WINDOW:
            raise ValueError('Choose a positive window of at most 24 hours.')
        if self.source not in (None, 'sportsgameodds', *VENUES) or self.league not in (None, *SPORTS):
            raise ValueError('Unknown source or league.')
        if (self.game is not None and not _ID.fullmatch(self.game)
                or self.offer is not None and not _HASH.fullmatch(self.offer)):
            raise ValueError('Invalid game or offer identifier.')
        if not 1 <= self.page <= MAX_PAGE or not 1 <= self.limit <= MAX_ROWS:
            raise ValueError('Page or row limit is out of bounds.')

    def params(self):
        return {**asdict(self), 'count': self.limit + 1, 'offset': (self.page - 1) * self.limit}


_OFFERS = """SELECT s.id AS revision,s.offer_id,s.created_at AS published_at,
    s.payload#>>'{row,venue}' AS venue,s.payload#>>'{row,league}' AS league,
    s.payload#>>'{row,family}' AS family,s.payload#>>'{row,line}' AS line,s.payload#>>'{row,side}' AS side,
    s.payload#>>'{row,kickoff}' AS kickoff,s.payload#>>'{game_link,status}' AS matching,
    s.payload#>>'{game_link,sgo_event_id}' AS game,s.payload#>>'{book,market_id}' AS native_market_id,
    s.payload#>>'{book,event_id}' AS native_event_id,s.payload#>>'{book,outcome_id}' AS outcome_id,
    s.payload#>>'{book,sequence}' AS book_sequence,s.payload#>>'{book,valid_until}' AS book_valid_until,
    s.payload#>>'{book,reason}' AS book_disposition,s.payload#>>'{book,received_at}' AS book_received_at,
    s.payload#>>'{book,levels,0,quantity}' AS observed_quantity,
    s.payload#>>'{row,times,confirmed_at}' AS confirmed_at,s.payload#>>'{row,times,admitted_at}' AS admitted_at,
    s.payload#>>'{row,times,calculated_at}' AS calculated_at,s.payload#>>'{row,display,posted_odds}' AS ask,
    s.payload#>>'{row,display,fair_odds}' AS fair_odds,s.payload#>>'{row,posted,native_price_probability}' AS price,
    s.payload#>>'{reference,probability}' AS probability,s.payload#>>'{reference,book}' AS reference_book,
    s.payload#>>'{dashboard_calculation,net_ev_ratio}' AS ev,s.payload#>>'{dashboard_calculation,basis_usd}' AS stake,
    s.payload#>>'{dashboard_calculation,target_profit_usd}' AS net_win_target,
    s.payload#>>'{dashboard_calculation,version}' AS calculation_version,
    s.payload#>>'{dashboard_depth,best_level_purchase_usd}' AS usable_size,
    s.payload#>>'{sgo_delivery,receipt_sha256}' AS reference_receipt,
    s.payload#>>'{sgo_delivery,received_at}' AS reference_received_at,
    s.payload#>>'{row,reference_checked_at}' AS reference_checked_at,
    s.payload->>'reference_delivery_revision' AS reference_generation,
    ARRAY(SELECT receipt->>'sha256' FROM jsonb_array_elements(s.payload#>'{book,receipts}') receipt
          WHERE receipt ? 'sha256' LIMIT 6) AS native_receipts,
    ARRAY(SELECT witness->>'input_id' FROM jsonb_array_elements(COALESCE(s.payload#>'{reference,required_input_prices}',
          s.payload#>'{reference,prices}')) witness LIMIT 24) AS reference_inputs
    FROM public.native_trading_snapshot s
    WHERE s.created_at >= %(start)s AND s.created_at < %(end)s
      AND (%(offer)s::text IS NULL OR s.offer_id=%(offer)s)
      AND (%(game)s::text IS NULL OR %(game)s IN (s.payload#>>'{game_link,sgo_event_id}',
          s.payload#>>'{game_link,canonical_game_id}',s.payload#>>'{book,event_id}'))
      AND (%(league)s::text IS NULL OR s.payload#>>'{row,league}'=%(league)s)
      AND (%(source)s::text IS NULL OR s.payload#>>'{row,venue}'=%(source)s
           OR (%(source)s='sportsgameodds' AND s.payload ? 'sgo_delivery'))
    ORDER BY s.created_at DESC,s.id DESC LIMIT %(count)s OFFSET %(offset)s"""

_PAPER = f"""SELECT t.campaign_id,t.game_id,t.schedule_id,t.target_at,t.sportsbook_received_at,t.sportsbook_written_at,
    t.working_disposition,t.venue,t.market_id,t.request_market_id,t.request_selected_at,t.request_started_at,
    t.response_at,t.http_status,t.offer_revision,t.offer_committed_at,t.decision_read_at,t.decision_committed_at,
    t.confirmation_state,t.skip_reason,t.missing_stage,t.not_started_reason,g.source_event_id,{TRACE_COLUMNS}
    FROM public.paper_t10_trail t {TRACE_JOINS} JOIN public.ev_experiment_game g ON g.id=t.game_id
    WHERE t.target_at >= %(start)s AND t.target_at < %(end)s
      AND (%(game)s::text IS NULL OR %(game)s IN (t.game_id,g.source_event_id))
      AND (%(league)s::text IS NULL OR COALESCE(g.event->>'league',g.event->>'competition')=%(league)s)
      AND (%(source)s::text IS NULL OR t.venue=%(source)s OR %(source)s='sportsgameodds')
      AND (%(offer)s::text IS NULL OR EXISTS (SELECT 1 FROM public.native_trading_snapshot s
           WHERE s.id=t.offer_revision AND s.offer_id=%(offer)s))
    ORDER BY t.target_at DESC,t.campaign_id,t.game_id,t.schedule_id LIMIT %(count)s OFFSET %(offset)s"""

_PULLS = """SELECT p.pull_id,p.requested_at,p.state AS research_disposition,r.attempt_id,r.receipt_sha256,r.received_at,
    p.details->>'reason' AS research_reason,p.details->>'working_disposition' AS working_disposition
    FROM public.market_pull p LEFT JOIN public.market_pull_receipt r USING(pull_id)
    WHERE p.requested_at >= %(start)s AND p.requested_at < %(end)s
      AND (%(league)s::text IS NULL OR COALESCE(p.request_scope->>'league',p.request_scope->>'leagueID')=%(league)s)
      AND (%(game)s::text IS NULL OR EXISTS (SELECT 1 FROM public.market_pull_scope s
          WHERE s.pull_id=p.pull_id AND s.event_id=%(game)s))
    ORDER BY p.requested_at DESC,p.pull_id,r.attempt_id LIMIT %(count)s OFFSET %(offset)s"""


def _record_sets(scope, connector):
    with inspection(connector) as db:
        db.execute("SET LOCAL jit='off'")
        schema = db.execute('SELECT max(version) version FROM public.schema_migration').fetchone()['version']
        status = db.execute("""SELECT status#>'{worker_health,feeds}' AS feeds,
            status#>'{background_work,progress,dashboard_depth,novig_recent_book_attempts}' AS novig_attempts,
            status#>'{background_work,progress,dashboard_depth,novig_detail_publications}' AS novig_writes,
            heartbeat_at FROM public.data_runtime WHERE singleton""").fetchone() or {}
        paper = _section(db, _PAPER, scope)
        for row in paper['rows']:
            project_trace(row)
        return schema, status, {
            'offers': _section(db, _OFFERS, scope),
            'paper': paper,
            'research': _research_section(db, scope),
        }


def _section(db, query, scope):
    try:
        with db.transaction():
            rows = db.execute(query, scope.params()).fetchall()
    except Error as error:
        return {'state': 'unavailable', 'reason': 'query_time_bound' if error.sqlstate == '57014'
                else 'evidence_relation_unavailable', 'rows': []}
    return _page(rows, scope)


def _research_section(db, scope):
    if scope.source not in (None, 'sportsgameodds') or scope.offer:
        return dict(state='outside_scope', rows=[])
    section = _section(db, _PULLS, scope)
    for row in section['rows']:
        if row['research_reason'] is not None:
            row['research_reason'] = pull_failure_reason(row['research_reason'])
        disposition = row['working_disposition']
        if disposition is not None and disposition not in ('admitted', 'enqueued', 'committed', 'deferred', 'refused'):
            row['working_disposition'] = 'unclassified'
    return section


def _page(rows, scope):
    has_more = len(rows) > scope.limit
    return dict(state='partial' if has_more else 'observed' if rows else 'empty',
                reason=('row_limit' if scope.page < MAX_PAGE else 'page_limit') if has_more else None,
                next_page=scope.page + 1 if has_more and scope.page < MAX_PAGE else None,
                rows=rows[:scope.limit])


def _sgo_accounting(scope, ledger):
    # The ledger constructor performs schema maintenance. Open its existing file read-only.
    if not ledger.is_file():
        return dict(state='unavailable', reason='accounting_ledger_missing', rows=[])
    query = """SELECT r.id AS attempt_id,r.status,r.reserved,r.charged,r.created_at AS reservation_at,
        c.category,c.league,t.http_status,t.response_at,t.response_sha256 AS receipt_sha256
        FROM sgo_object_reservation r LEFT JOIN sgo_reservation_context c ON c.reservation_id=r.id
        LEFT JOIN sgo_request_trace t ON t.reservation_id=r.id
        WHERE r.created_at>=:start AND r.created_at<:end AND (:league IS NULL OR c.league=:league)
        AND (:game IS NULL OR json_extract(t.query,'$.eventIDs')=:game)
        ORDER BY r.created_at DESC,r.id LIMIT :count OFFSET :offset"""
    params = {**scope.params(), 'start': scope.start.timestamp(), 'end': scope.end.timestamp()}
    try:
        with closing(sqlite3.connect(ledger.as_uri() + '?mode=ro', uri=True, timeout=.1)) as db:
            deadline = monotonic() + 0.25
            db.set_progress_handler(lambda: monotonic() >= deadline, 5000)
            db.row_factory = sqlite3.Row
            rows = [dict(row) for row in db.execute(query, params)]
    except sqlite3.Error:
        return dict(state='unavailable', reason='accounting_ledger_read_failed', rows=[])
    for row in rows:
        for key in ('reservation_at', 'response_at'):
            if row[key] is not None:
                row[key] = datetime.fromtimestamp(row[key], timezone.utc)
    return _page(rows, scope)


def _original_index(hashes, root):
    captures = {digest: [] for digest in sorted(value for value in hashes
                                              if isinstance(value, str) and _HASH.fullmatch(value))}
    gaps = []
    if not captures:
        return dict(receipts=captures, gaps=gaps, available=False)
    available = False
    for name, directory_path in (('ordinary', root), ('protected_t10', root / PROTECTED_DIRECTORY)):
        try:
            db = readonly(directory_path)
            if db is None:
                continue
            with closing(db):
                gaps.extend(dict(row, store=name) for row in db.execute('SELECT * FROM gap ORDER BY reason LIMIT 16'))
                for digest in captures:
                    rows = db.execute('SELECT id,received_at FROM receipt WHERE sha256=? ORDER BY received_at,id LIMIT 2',
                                      (digest,)).fetchall()
                    captures[digest].extend(dict(row, store=name,
                        body_present=(directory_path / (digest + '.json.gz')).is_file()) for row in rows)
                available = True
        except sqlite3.Error:
            continue
    return dict(receipts=captures, gaps=gaps, available=available, capture_limit_per_store=2)


def _milliseconds(start, end):
    if start and end:
        duration = stamp(end) - stamp(start)
        if duration >= timedelta(0):
            return round(duration.total_seconds() * 1000, 3)
    return None


def _book_replay(db, revision, offer):
    profit = offer.get('net_win_target') if offer.get('calculation_version') == net_win.VERSION else None
    if not (offer['stake'] or profit) or not offer['price'] or not offer['probability']:
        return {'state': 'unavailable', 'reason': 'committed_valuation_inputs_missing'}
    inputs = db.execute("""SELECT payload->'book' book,payload->'record' record,payload#>'{fee_mode,enabled}' fees,
        payload#>>'{dashboard_depth,valid_until}' lifecycle_until
        FROM public.native_trading_snapshot WHERE id=%s""", (revision,)).fetchone()
    if not inputs or not inputs['lifecycle_until']:
        return {'state': 'unavailable', 'reason': 'committed_lifecycle_missing'}
    book = inputs['book']
    from app.collection.native_trading_identity import expected

    terms = dict(at=stamp(offer['calculated_at']), probability=offer['probability'],
                 expected=expected(inputs['record']), fees_enabled=inputs['fees'])
    image = dict(book, valid_until=inputs['lifecycle_until'])
    value = (net_win.evaluate(image, target=profit, **terms) if profit else
             evaluate_at_stake(image, stake=offer['stake'], price_limit=offer['price'], minimum='0', **terms))
    ev = value.get('modeled_net_ev')
    size = value.get('best_level_purchase_usd')
    try:
        probability = Fraction(offer['probability'])
        fair = exact_wire(1 / probability)
        agrees = (ev is not None and Fraction(ev) == Fraction(offer['ev'])
                  and size is not None and Fraction(size) == Fraction(offer['usable_size']))
    except (TypeError, ValueError, ArithmeticError):
        agrees, fair = False, None
    return dict(state='matches' if agrees else 'differs', ev=ev, usable_size=size, fair_decimal=fair,
                posted_probability=offer['price'], fees_enabled=inputs['fees'])


def _foreground(scope, path):
    if path is None:
        return dict(state='unavailable', reason='foreground_capture_not_supplied', rows=[])
    try:
        entries = _read_json(path, 256 * 1024)
        if not isinstance(entries, list) or len(entries) > 128:
            raise ValueError('Foreground capture exceeds its entry limit.')
        marks = []
        # Existing foreground reports can also contain the retired Follow surface.
        names = {f'predict-{surface}-{outcome}': (surface, outcome)
                 for surface in ('dashboard', 'inspector', 'games', 'follow') for outcome in ('visible', 'superseded')}
        for entry in entries:
            if not isinstance(entry, dict) or entry.get('name') not in names:
                continue
            item = entry['detail']
            observed = stamp(item['observed_at'])
            if not scope.start <= observed < scope.end:
                continue
            surface, outcome = names[entry['name']]
            if not re.fullmatch(r'[0-9a-f]{32}', item['operation_id']):
                raise ValueError('Invalid foreground operation identifier.')
            revisions = [value for value in item.get('revisions', ())[:64] if isinstance(value, str) and _HASH.fullmatch(value)]
            latency = item.get('response_to_visible_ms')
            publish = item.get('publication_id')
            # The worktable can pair a base snapshot with a newer Novig overlay.
            if publish is not None and not re.fullmatch(r'[0-9a-f]{32}(?:-[0-9a-f]{32})?', publish):
                raise ValueError('Invalid foreground publication identifier.')
            coverage = {key: item[key] for key in ('received_count', 'visible_count', 'outside_viewport')
                        if outcome == 'visible' and type(item.get(key)) is int and item[key] >= 0}
            if outcome == 'visible':
                quotes = [quote for quote in item.get('novig', [])[:64]
                          if isinstance(quote, dict) and quote.get('revision') in revisions]
                ready = {quote['revision']: stamp(quote['ready_at']) for quote in quotes if quote.get('ready_at')}
                depth = [quote['revision'] for quote in quotes if quote.get('depth_visible') is True]
                if ready:
                    coverage['ready_at'] = ready
                if depth:
                    coverage['depth_visible'] = depth
            marks.append(dict(operation_id=item['operation_id'], surface=surface, disposition=outcome,
                publication_id=publish, revisions=revisions, observed_at=observed, **coverage,
                **{key: stamp(item[key]) for key in ('request_at','read_at','served_at','response_at','snapshot_built_at')
                   if item.get(key)},
                response_to_visible_ms=round(latency, 3) if isinstance(latency, (float, int))
                and math.isfinite(latency) and latency >= 0 else None))
        return dict(state='observed' if marks else 'empty', rows=marks)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return dict(state='unavailable', reason='foreground_capture_invalid_or_unreadable', rows=[])


def report(scope, *, connector=connect, installed_revision=None, prepared=None, state_root=None, foreground=None):
    if installed_revision is not None and not re.fullmatch(r'[0-9a-f]{40}', installed_revision):
        raise ValueError('Installed revision must be a complete Git SHA.')
    root = directory(state_root)
    schema, status, sections = _record_sets(scope, connector)
    sections['accounting'] = (_sgo_accounting(scope, root.parent / 'sportsgameodds-ledger.sqlite3')
                              if scope.source in (None, 'sportsgameodds') and not scope.offer
                              else dict(state='outside_scope', rows=[]))
    attempts = []
    if scope.source in (None, 'novig') and not scope.league:
        writes = {row['operation_id']: row for row in status.get('novig_writes') or [] if row.get('operation_id')}
        for row in reversed(status.get('novig_attempts') or []):
            if (scope.start <= stamp(row['selected_at']) < scope.end
                    and (not scope.game or row['native_event_id'] == scope.game)
                    and (not scope.offer or scope.offer in row.get('validated_offers', ())
                         or scope.offer in row.get('rejected_offers', {}))):
                attempt = {key: row.get(key) for key in ('operation_id', 'attempt_id', 'scheduled_due_at',
                    'selected_at', 'started_at', 'response_at', 'http_status', 'receipt_sha256', 'failure_phase',
                    'native_event_id', 'market_id', 'reason', 'validated_offers', 'rejected_offers', 'receipt_id',
                    'book_sequence', 'starts_at', 'valid_until', 'publication', 'published_rows', 'commit_observed_by')}
                write = writes.get(row.get('operation_id'), {})
                attempt['exact_outcomes'] = {cid: item for cid, item in write.get('exact_outcomes', {}).items()
                                             if not scope.offer or cid == scope.offer}
                attempt['failure_type'] = (row.get('failure') or write.get('failure') or {}).get('exception')
                attempt['latency_ms'] = dict(scheduled_wait=_milliseconds(row.get('scheduled_due_at'), row.get('started_at')),
                    selected_to_dispatch=_milliseconds(row.get('selected_at'), row.get('started_at')),
                    metadata=row.get('metadata_ms'), admission=row.get('admission_wait_before_http_ms'),
                    http=_milliseconds(row.get('started_at'), row.get('response_at')),
                    validation=write.get('validation_ms'), queue=write.get('ordered_queue_ms'),
                    market_fence=write.get('market_fence_ms'),
                    receipt_to_commit=_milliseconds(row.get('response_at'), row.get('commit_observed_by')))
                attempts.append(attempt)
    offset = (scope.page - 1) * scope.limit
    sections['novig_attempts'] = _page(attempts[offset:offset + scope.limit + 1], scope)
    offers = sections['offers']['rows']
    browser = _foreground(scope, foreground)
    revisions = {row['revision'] for row in offers}
    if scope.source or scope.game or scope.league or scope.offer:
        browser['rows'] = [row for row in browser['rows'] if revisions.intersection(row['revisions'])]
    sections['foreground'] = browser
    # Original receipt scope is keyed by digest. It proves manifest presence, not an accepted offer.
    originals = _original_index({row.get(key) for section in ('offers', 'research', 'accounting')
                                 for row in sections[section]['rows']
                                 for key in ('reference_receipt', 'receipt_sha256')}, root)
    board = (prepared or PreparedViews()).frame('dashboard', at=scope.end)
    board_at = board.get('snapshot_built_at')
    in_window = board_at and scope.start <= stamp(board_at) < scope.end
    board_rows = {row.get('revision') for group in board.get('rows', ())
                  for row in (group, *group.get('other_quotes', ()))} if in_window else set()
    committed = {(cid, item['revision']): write for write in status.get('novig_writes') or ()
                 if write.get('commit_observed_by') and write.get('published_rows')
                 for cid, item in write.get('exact_outcomes', {}).items() if item.get('revision')}
    for row in offers:
        witnesses = [operation for operation in browser['rows'] if row['revision'] in operation['revisions']]
        visible = sorted((operation for operation in witnesses if operation['disposition'] == 'visible'),
                         key=lambda operation: operation['observed_at'])
        # Snapshot creation is the projection clock. Only the writer can
        # attest a commit, and only a visible foreground mark proves paint.
        write = committed.get((row['offer_id'], row['revision']), {})
        row.update(commit_observed_by=write.get('commit_observed_by'), receipt_id=write.get('receipt_id'),
                   acquisition_operation_id=write.get('operation_id'))
        row['first_visible'] = {}
        row['paint'] = {}
        for operation in visible:
            surface, observed = operation['surface'], operation['observed_at']
            if surface not in row['first_visible']:
                row['first_visible'][surface] = observed
                ready = operation.get('ready_at', {}).get(row['revision'])
                row['paint'][surface] = dict(operation_id=operation['operation_id'], ready_at=ready,
                    ready_to_visible_ms=_milliseconds(ready, observed),
                    reference_to_visible_ms=_milliseconds(row.get('reference_received_at'), observed))
            # A visible row can have its depth outside the viewport. A later
            # frame can prove depth without rewriting the first row clock.
            paint = row['paint'][surface]
            if 'depth_at' not in paint and row['revision'] in operation.get('depth_visible', ()):
                deadline = row.get('book_valid_until')
                paint.update(depth_at=observed, depth_operation_id=operation['operation_id'],
                    receipt_to_depth_ms=_milliseconds(row.get('book_received_at'), observed),
                    within_deadline=observed < stamp(deadline) if deadline else None)
        row['operations'] = [operation['operation_id'] for operation in witnesses[:8]]
        row['stages'] = dict(acquisition='observed' if any(row['native_receipts']) else 'receipt_gap',
            admission='observed' if row['admitted_at'] else 'admission_clock_gap',
            matching=row['matching'] or 'matching_gap',
            calculation='observed' if row['ev'] is not None else 'valuation_unavailable',
            offer_publication='stored_revision',
            board_publication='published_landing' if row['revision'] in board_rows else 'landing_frame_evidence_gap',
            http_response='observed' if witnesses else 'http_operation_evidence_gap',
            visible='observed' if visible else 'visible_frame_evidence_gap')
        row['first_missing_stage'] = next((stage for stage, state in row['stages'].items()
            if state not in ('observed', 'matched', 'stored_revision', 'published_landing')), None)
        row['latency_ms'] = dict(receipt_to_commit=_milliseconds(row['book_received_at'], row['commit_observed_by']),
            receipt_to_admission=_milliseconds(row['book_received_at'], row['admitted_at']),
            admission_to_offer=_milliseconds(row['admitted_at'], row['published_at']),
            offer_to_board=_milliseconds(row['published_at'], board_at) if row['revision'] in board_rows else None)
    replay = next((row for row in offers if row['ev'] is not None), None)
    if replay:
        try:
            with inspection(connector) as db:
                replay['replay'] = _book_replay(db, replay['revision'], replay)
        except (Error, ArithmeticError, ValueError, TypeError, KeyError):
            replay['replay'] = dict(state='unavailable', reason='valuation_replay_inputs_unavailable')
    counts = {key: dict(Counter(row.get(key) for row in (offer['stages'] for offer in offers)))
              for key in offers[0]['stages']} if offers else {}
    timings = {}
    for stage in ('receipt_to_commit', 'receipt_to_admission', 'admission_to_offer', 'offer_to_board'):
        samples = sorted((value, row['revision']) for row in offers if (value := row['latency_ms'][stage]) is not None)
        timings[stage] = dict(n=len(samples), median_ms=median(value for value, _ in samples) if samples else None,
                              worst_ms=samples[-1][0] if samples else None,
                              worst_revision=samples[-1][1] if samples else None)
    feeds = [{key: row.get(key) for key in ('provider','owner','state','reason','last_attempt_at','last_accepted_at',
              'last_response_at','last_publication_at','next_due_at')}
             for row in status.get('feeds') or () if (not scope.source or row['provider'] == scope.source)]
    value = dict(version=VERSION, scope=asdict(scope), installed_revision=installed_revision, schema=schema,
        sections=sections, counts=counts, latency_ms=timings, originals=originals,
        board=dict(state='observed' if in_window else 'outside_window_or_unavailable',
                   publication_id=board.get('snapshot_version') if in_window else None, published_at=board_at),
        health=dict(heartbeat_at=status.get('heartbeat_at'), feeds=feeds),
        evidence_gaps=['historical_consuming_operations_not_retained', 'market_universe_not_enumerated'],
        provider_requests=0, scheduled_calculations=0)
    if len(encode(value)) > MAX_BYTES:
        return dict(version=VERSION, scope=asdict(scope), state='partial', reason='response_byte_limit',
                    installed_revision=installed_revision, schema=schema)
    return value


def encode(value):
    return json.dumps(value, default=datetime.isoformat, sort_keys=True, separators=(',', ':'), allow_nan=False)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--start', required=True, type=stamp)
    parser.add_argument('--end', required=True, type=stamp)
    parser.add_argument('--installed-revision')
    parser.add_argument('--foreground-evidence', type=Path)
    for name in ('source', 'league', 'game', 'offer'):
        parser.add_argument('--' + name)
    parser.add_argument('--page', type=int, default=1)
    parser.add_argument('--limit', type=int, default=25)
    args = vars(parser.parse_args())
    revision = args.pop('installed_revision')
    foreground = args.pop('foreground_evidence')
    try:
        print(encode(report(Scope(**args), installed_revision=revision, foreground=foreground)))
    except ValueError as error:
        parser.error(str(error))
    except Error:
        print(encode(dict(version=VERSION, state='unavailable', reason='inspection_connection_unavailable')))
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
