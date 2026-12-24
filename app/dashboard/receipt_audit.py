"""Read-only receipt and exact revision views over their owning stores."""

from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
from time import monotonic

from psycopg import Error

from app.collection.original_receipts import PROTECTED_DIRECTORY, directory
from app.collection.sportsgameodds_ledger import RECEIPT_TRACE_FIELDS
from app.storage.acquisition_snapshot import pull_failure_reason
from app.storage.receipt_audit import BOOK_MINUTES, RETENTION, STREAM_RETENTION, USE_RETENTION, inputs
from app.storage.store import connect, stamp
from .admin_database import inspection
from .data_flow_audit import MAX_PAGE, MAX_ROWS, MAX_WINDOW, _page
from .paper_t10_api import TRACE_COLUMNS, TRACE_JOINS, project_trace
from .prepared_views import PreparedViews

CONTRACT = 'predict-receipt-audit-1'
SOURCES = frozenset(('sportsgameodds', 'novig', 'kalshi', 'polymarket_us'))
DISPOSITIONS = frozenset(('valid_empty', 'accepted', 'mixed', 'rejected', 'unknown',
                          'not_parsed', 'received', 'response_unavailable', 'not_dispatched',
                          'incomplete', 'outcome_unknown'))
IDENTITY = re.compile(r'[A-Za-z0-9_.:-]{1,128}')
REVISION = re.compile(r'[a-f0-9]{64}')
LOCATOR = re.compile(r'(?:/data/[0-9]{1,6}|/nextCursor|/data|/success)')
SAFE_SCOPE = frozenset(('leagueID', 'eventIDs', 'oddID', 'bookmakerID', 'sportID',
                        'startsAfter', 'startsBefore', 'live', 'finalized', 'limit', 'cursor'))
CANDIDATE_LIMIT = MAX_PAGE * MAX_ROWS + 1
OUTSIDE = dict(state='outside_scope', reason=None, next_page=None, rows=[])


@dataclass(frozen=True)
class ReceiptScope:
    start: datetime
    end: datetime
    source: str | None = None
    disposition: str | None = None
    game: str | None = None
    receipt: str | None = None
    revision: str | None = None
    page: int = 1
    limit: int = 25
    identity: str | None = None

    def __post_init__(self):
        if (self.start.utcoffset() is None or self.end.utcoffset() is None
                or not timedelta(0) < self.end-self.start <= MAX_WINDOW):
            raise ValueError('Choose a valid interval with a time zone')
        if self.source is not None and self.source not in SOURCES:
            raise ValueError('Unknown source')
        if self.disposition is not None and self.disposition not in DISPOSITIONS:
            raise ValueError('Unknown disposition')
        if any(value is not None and not IDENTITY.fullmatch(value) for value in (self.receipt, self.game, self.identity)):
            raise ValueError('Unknown identity')
        if self.revision is not None and (self.receipt or not REVISION.fullmatch(self.revision)):
            raise ValueError('Choose an exact offer revision')
        if not 1 <= self.page <= MAX_PAGE or not 1 <= self.limit <= MAX_ROWS:
            raise ValueError('Page or row limit is out of bounds')

    def params(self):
        return {**asdict(self), 'count': self.limit + 1, 'offset': (self.page - 1) * self.limit}


def _at(value):
    return datetime.fromtimestamp(value, timezone.utc) if value is not None else None


def _receipt_scope(value):
    query = json.loads(value)
    if not isinstance(query, dict):
        return {}
    return {key: '[present]' if key == 'cursor' else field for key, field in query.items() if key in SAFE_SCOPE
            and (isinstance(field, (int, bool)) or isinstance(field, str) and len(field) <= 1024
                 and re.fullmatch(r'[A-Za-z0-9_.,:+-]+|\[present\]', field))}


def _sqlite(path):
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.1)
    db.row_factory = sqlite3.Row
    deadline = monotonic() + .25
    db.set_progress_handler(lambda: monotonic() >= deadline, 1000)
    return db


def _ledger(scope, root, *, attempt=None):
    path = root.parent / 'sportsgameodds-ledger.sqlite3'
    try:
        with closing(_sqlite(path)) as db:
            columns = {row['name'] for row in db.execute('PRAGMA table_info(sgo_request_trace)')}
            projection = ','.join(f't.{name}' if name in columns else f'NULL AS {name}'
                                  for name in RECEIPT_TRACE_FIELDS)
            if attempt is not None:
                where, args = 't.reservation_id=?', [attempt]
            else:
                where = 't.response_at>=? AND t.response_at<?'
                args = [scope.start.timestamp(), scope.end.timestamp()]
                if scope.identity:
                    matches = ['t.reservation_id=?', 't.response_sha256=?']
                    args.extend((scope.identity.removeprefix('sgo:'), scope.identity))
                    if 'pull_id' in columns:
                        matches.append('t.pull_id=?')
                        args.append(scope.identity)
                    where += ' AND (' + ' OR '.join(matches) + ')'
            trace = db.execute(f'''SELECT t.reservation_id AS attempt_id,t.query,t.http_status,t.response_at,
                t.response_sha256 AS digest,r.status AS accounting_state,r.reserved,r.charged,
                r.created_at AS reservation_at,r.resolved_at,c.category,{projection}
                FROM sgo_request_trace t JOIN sgo_object_reservation r ON r.id=t.reservation_id
                LEFT JOIN sgo_reservation_context c ON c.reservation_id=t.reservation_id
                WHERE {where} ORDER BY t.response_at DESC,t.reservation_id DESC LIMIT {CANDIDATE_LIMIT}''', args)
            rows = [dict(row) for row in trace]
    except sqlite3.Error:
        return [], 'sgo_ledger_unavailable'
    return rows, 'candidate_limit' if len(rows) == CANDIDATE_LIMIT else None


def _evidence(db, query, values):
    try:
        with db.transaction():
            return db.execute(query, values).fetchall(), None
    except Error as error:
        reason = 'query_time_bound' if error.sqlstate in ('57014', '55P03', '53400') else 'evidence_relation_unavailable'
        return [], reason


def _sections(rows, scope, reason=None, *, paginate=True):
    section = _page(rows, scope) if paginate else dict(state='observed' if rows else 'empty',
                                                        reason=None, next_page=None, rows=rows)
    if reason:
        section.update(state='partial' if rows else 'unavailable', reason=reason)
    return section


def _retained_page(row, pages):
    """Recover only attested families for receipts predating compact page summaries."""
    for page in pages:
        if (page.get('attempt_id') != row['attempt_id'] or page.get('pull_id') != row['pull_id']
                or page.get('receipt_sha256') != row['receipt_sha256'] or not page.get('received_at')
                or stamp(page['received_at']) != row['received_at']):
            continue
        confirmed = set(page.get('confirmed_event_ids') or ())
        events = {}
        for key in row['membership'].get('event_ids', ()):
            families = (page.get('confirmed_families') or {}).get(key) or ()
            if key in confirmed and families:
                events[key] = dict(families=sorted(set(families) & {'moneyline', 'spread', 'total'}),
                                   source='manual_refresh')
        return dict(attempt_id=row['attempt_id'], events=events)


def _sgos(db, trace):
    if not trace:
        return [], None
    rows, failure = _evidence(db, '''SELECT r.attempt_id,r.membership,r.received_at,r.receipt_sha256,
        p.details->'reference_evidence' AS evidence,
        p.details#>'{event_retrieval,omitted_requested_event_ids}' AS omitted,
        p.pull_id,p.state,p.details->>'reason' reason,p.details->>'working_disposition' working
        FROM public.market_pull_receipt r JOIN public.market_pull p USING(pull_id)
        WHERE r.attempt_id=ANY(%s) ORDER BY r.attempt_id,p.pull_id LIMIT 4096''',
        ([row['attempt_id'] for row in trace],))
    pages = []
    if any(not row['evidence'] and row['membership'].get('event_ids') for row in rows):
        latest, _ = _evidence(db, """SELECT status#>'{worker_health,diagnostics,manual_reference_refresh,pages}'
            AS pages FROM public.data_runtime WHERE singleton""", ())
        pages = (latest[0]['pages'] or []) if latest else []
    by_attempt = {}
    for row in rows:
        if not row['evidence'] and pages:
            row['evidence'] = _retained_page(row, pages)
        by_attempt.setdefault(row['attempt_id'], []).append(row)
    pull_ids = sorted({pull for row in trace for pull in _pull_ids(row)})
    pulls, pull_failure = _evidence(db, '''SELECT pull_id,requested_at,state,details->>'reason' reason,
        details->>'working_disposition' working FROM public.market_pull WHERE pull_id=ANY(%s)''',
        (pull_ids,)) if pull_ids else ([], None)
    pull_map = {pull['pull_id']: pull for pull in pulls}
    return [_sgo_row(row, by_attempt.get(row['attempt_id'], ()), pull_map) for row in trace], failure or pull_failure


def _pull_ids(row):
    members = json.loads(row['member_pull_ids']) if row['member_pull_ids'] else []
    return [value for value in (row['pull_id'], *members) if isinstance(value, str) and IDENTITY.fullmatch(value)]


def _sgo_row(row, receipts, pull_map):
    # A paid physical response can appear in more than one logical pull.
    games = sorted({event for accepted in receipts for key in ('event_ids', 'physical_event_ids')
                    for event in accepted['membership'].get(key, ()) if IDENTITY.fullmatch(event)})
    summaries, omitted = {}, set()
    for accepted in receipts:
        if not row['digest'] or accepted.get('receipt_sha256') != row['digest']:
            continue
        omitted.update(key for key in accepted.get('omitted') or () if IDENTITY.fullmatch(key))
        evidence = accepted.get('evidence') or {}
        if evidence.get('attempt_id') == row['attempt_id']:
            members = set(accepted['membership'].get('event_ids', ()))
            summaries.update({key: value for key, value in evidence['events'].items()
                              if key in members and IDENTITY.fullmatch(key)})
    count = row['item_count']
    if count is None and receipts:
        count = len(games)
    state = row['parse_state'] or (('accepted' if count else 'valid_empty') if receipts else 'unknown')
    pulls = _pull_ids(row)
    primary = row['pull_id'] or (receipts[0]['pull_id'] if receipts else None)
    pull_facts = [pull_map.get(pull) or next((entry for entry in receipts if entry['pull_id'] == pull), {})
                  for pull in pulls or ([primary] if primary else [])]
    research = [dict(pull_id=fact['pull_id'], state=fact['state'], requested_at=fact.get('requested_at'),
                     reason=pull_failure_reason(fact['reason']) if fact.get('reason') else None,
                     working_disposition=fact['working'] if fact.get('working') in (
                         'admitted', 'enqueued', 'committed', 'deferred', 'refused') else None)
                for fact in pull_facts if fact]
    transport = row['transport_outcome'] or ('received' if row['response_at'] is not None else 'unknown')
    return dict(receipt_id='sgo:'+row['attempt_id'], attempt_id=row['attempt_id'], source='sportsgameodds',
                lane=row['lane'] or row['category'], pull_id=primary, parent_attempt_id=row['parent_attempt_id'],
                http_status=row['http_status'], digest=row['digest'], received_at=_at(row['response_at']),
                dispatched_at=_at(row['dispatch_at']), transport_disposition=transport,
                transport_reason=_safe_code(row['transport_reason']), parse_disposition=state,
                parse_reason=_safe_code(row['parse_reason']),
                item_locator=row['item_locator'] if row['item_locator'] and LOCATOR.fullmatch(row['item_locator']) else None,
                admission_disposition='accepted' if receipts else None,
                downstream_write_count=0 if receipts and state == 'valid_empty' else None,
                parsed_at=_at(row['parsed_at']), item_count=count, scope=_receipt_scope(row['query']),
                retention=dict(state=_safe_code(row['retention_state']) or 'unknown', reason=_safe_code(row['retention_reason']),
                               captured_at=_at(row['retained_at']), original_id=_safe_code(row['original_id']),
                               lane=_safe_code(row['retention_lane'])),
                accounting=dict(state=row['accounting_state'], reserved=row['reserved'], charged=row['charged'],
                                reservation_at=_at(row['reservation_at']), resolved_at=_at(row['resolved_at'])),
                research=research if (row['lane'] or '').startswith('checkpoint') else [],
                working_pulls=research if not (row['lane'] or '').startswith('checkpoint') else [],
                omitted_event_ids=sorted(omitted.difference(games))[:MAX_ROWS],
                _summaries=summaries, _games=games)


def _safe_code(value):
    return value if isinstance(value, str) and IDENTITY.fullmatch(value) else None


def _native(db, scope, *, receipt=None):
    if receipt is not None:
        where, values = 'n.receipt_id=%(receipt)s', {'receipt': receipt}
    else:
        where = """n.received_at>=%(start)s AND n.received_at<%(end)s
          AND (%(source)s::text IS NULL OR n.source=%(source)s)
          AND (%(identity)s::text IS NULL OR %(identity)s IN
               (n.receipt_id,n.digest,n.facts->>'attempt_id',n.facts->>'pull_id'))
          AND (%(disposition)s::text IS NULL OR %(disposition)s IN
               (n.facts->>'parse_disposition',n.facts->>'transport_disposition'))
          AND (%(game)s::text IS NULL OR n.facts#>>'{scope,game}'=%(game)s OR EXISTS (
              SELECT 1 FROM public.receipt_audit_item i WHERE i.receipt_id=n.receipt_id AND i.game_id=%(game)s))"""
        values = scope.params()
    rows, error = _evidence(db, f'''SELECT n.receipt_id,n.source,n.lane,n.received_at,n.digest,n.facts,n.book_expires_at
        FROM public.receipt_audit_native n WHERE {where}
        ORDER BY n.received_at DESC,n.receipt_id DESC LIMIT {CANDIDATE_LIMIT}''', values)
    items = [{**row['facts'], **{key: value for key, value in row.items() if key != 'facts'}} for row in rows]
    for row in items:
        # The first audit release incorrectly counted the requested market
        # for an unparsed HTTP error. Transport and request scope still hold.
        # A late 200 can instead have explicit decisions for each requested
        # side. These describe the reader cutoff, never a parsed quote.
        expired = (row['lane'] == 'http_fallback' and row.get('http_status') == 200
                   and row.get('parse_reason') in ('poll_reader_cutoff', 'poll_reader_cancelled'))
        if row.get('parse_disposition') == 'not_parsed' and not expired:
            row['item_count'] = None
    return items, error or ('candidate_limit' if len(items) == CANDIDATE_LIMIT else None)


def _count_items(db, rows):
    ids = [row['receipt_id'] for row in rows]
    if not ids:
        return None
    counts, error = _evidence(db, '''SELECT receipt_id,count(*) n,
        array_agg(locator) FILTER (WHERE receipt_id LIKE 'sgo:%%') AS locators,
        count(*) FILTER (WHERE disposition='pending') pending FROM public.receipt_audit_item
        WHERE receipt_id=ANY(%s) GROUP BY receipt_id''', (ids,))
    mapped = {row['receipt_id']: row for row in counts}
    for row in rows:
        known_items = row['source'] == 'sportsgameodds' or row.get('item_count') is not None
        tally = mapped.get(row['receipt_id'], {}) if known_items else {}
        known = tally.get('n', 0) if not error else None
        if known is not None and row.get('_summaries'):
            known += len(row['_summaries'].keys() - set(tally.get('locators') or ()))
        row['pending_count'] = tally.get('pending', 0) if not error else None
        if row['pending_count'] == 0:
            row.pop('pending_owner', None)
        total = row.get('item_count')
        row['accounted_count'] = known
        row['unaccounted_count'] = max(0, total-known) if total is not None and known is not None else None
        if row.get('lane') == 'http_fallback' and row['pending_count']:
            # This lane flushes after the worker finishes. A validation-only
            # legacy record cannot prove that work is still in progress.
            row.pop('pending_owner', None)
            row['admission_disposition'] = 'outcome_unknown'
        if row.get('last_stage') and known:
            continue
        row['last_stage'] = ('validation' if known else 'membership' if row.get('_games') else 'parse'
                             if row.get('parse_disposition') not in (None, 'unknown', 'not_parsed') else 'receipt')
    return error


def _incoming(db, scope, root):
    native, native_error = _native(db, scope) if scope.source != 'sportsgameodds' else ([], None)
    ledger, ledger_error = _ledger(scope, root) if scope.source in (None, 'sportsgameodds') else ([], None)
    sgo, sgo_error = _sgos(db, ledger)
    if scope.disposition:
        sgo = [row for row in sgo if scope.disposition in (row['parse_disposition'], row['transport_disposition'])]
    if scope.game:
        sgo = [row for row in sgo if scope.game in row['_games'] or
               scope.game in str(row['scope'].get('eventIDs', '')).split(',')]
    visible = sorted(native+sgo, key=lambda row: (row['received_at'], row['receipt_id']), reverse=True)
    offset = (scope.page-1)*scope.limit
    page = _sections(visible[offset:offset+scope.limit+1], scope, native_error or ledger_error or sgo_error)
    if scope.source is None and page['state'] == 'unavailable' and (not native_error or not ledger_error):
        page['state'] = 'partial'
    if error := _count_items(db, page['rows']):
        page.update(state='partial', reason=error)
    for row in page['rows']:
        row.pop('_games', None)
        row.pop('_summaries', None)
    return page


def _original(root, row):
    retention = row.get('retention') or {}
    original_id = retention.get('original_id')
    if not original_id or retention['state'] == 'not_retained':
        return retention
    path = root / PROTECTED_DIRECTORY if retention.get('lane') == 'protected_tminus10' else root
    try:
        with closing(_sqlite(path / 'manifest.sqlite3')) as db:
            match = db.execute('SELECT sha256,received_at FROM receipt WHERE id=?', (original_id,)).fetchone()
    except sqlite3.Error:
        return dict(retention, body_state='manifest_unavailable')
    if match is None or match['sha256'] != row.get('digest'):
        return dict(retention, body_state='manifest_evidence_missing')
    body = (path / (match['sha256'] + '.json.gz')).is_file()
    return dict(retention, body_state='available' if body else 'file_missing', manifest_at=match['received_at'])


def _summary_items(summaries, items, generations):
    """Merge by event before paging. A drained generation is not proof of a visible quote."""
    indexed = {item['locator']: item for item in items}
    for key, summary in summaries.items():
        counts = summary.get('counts', {})
        if summary.get('source') == 'manual_refresh':
            disposition, reason = 'admitted', 'manual_refresh_commit_confirmed'
        else:
            disposition = next((kind for kind in ('admitted', 'withdrawn', 'unchanged') if counts.get(kind)), 'excluded')
            reason = None if counts else 'event_metadata_only'
        item = indexed.setdefault(key, dict(locator=key, game_id=key, disposition=disposition,
            reason=reason, last_stage='admission', destinations=dict(reference_counts=counts, links=[]) if counts else [],
            compact_evidence=True))
        item['confirmed_main_families'] = sorted(summary['families'])
        item['unconfirmed_main_families'] = sorted({'moneyline', 'spread', 'total'} - set(summary['families']))
        item['reference_delivery'] = generations.get(key, 'unobserved')
    return [indexed[key] for key in sorted(indexed)]


def _receipt(db, scope, root):
    if ':' not in scope.receipt or scope.receipt.startswith('sgo:'):
        trace, trace_error = _ledger(scope, root, attempt=scope.receipt.removeprefix('sgo:'))
        rows, error = _sgos(db, trace)
        error = error or trace_error
    else:
        rows, error = _native(db, scope, receipt=scope.receipt)
    if not rows:
        return _sections([], scope, error or 'receipt_outside_retention_or_missing'), _sections([], scope), _sections([], scope)
    row, = rows
    error = error or _count_items(db, rows)
    row['retention'] = _original(root, row)
    historical_games = row.pop('_games', [])
    summaries = row.pop('_summaries', {})
    if historical_games:
        row['admitted_event_ids'] = historical_games[:MAX_ROWS]
    items, item_error = [], None
    if summaries:
        items, item_error = _evidence(db, '''SELECT locator,game_id,disposition,reason,last_stage,destinations
            FROM public.receipt_audit_item WHERE receipt_id=%s ORDER BY locator LIMIT 256''', (row['receipt_id'],))
        pending, pending_error = _evidence(db, '''SELECT event_id,
            completed AND cardinality(paused_venues)=0 AS completed
            FROM public.native_trading_reference_pending p WHERE event_id=ANY(%s)
            AND receipt_id=%s AND receipt_sha256=%s AND EXISTS (
                SELECT 1 FROM public.market_pull_receipt r WHERE r.attempt_id=%s
                  AND r.receipt_sha256=p.receipt_sha256 AND r.received_at=p.received_at
                  AND (r.membership->'event_ids') ? p.event_id)''',
            (list(summaries), row['receipt_id'], row['digest'], row['attempt_id']))
        generations = {entry['event_id']: 'drained' if entry['completed'] else 'pending' for entry in pending}
        items = _summary_items(summaries, items, generations)[scope.params()['offset']:]
        item_error = item_error or pending_error
    elif row['source'] == 'sportsgameodds' or row.get('item_count') is not None:
        items, item_error = _evidence(db, '''SELECT locator,game_id,disposition,reason,last_stage,destinations
            FROM public.receipt_audit_item WHERE receipt_id=%(id)s ORDER BY locator LIMIT %(count)s OFFSET %(offset)s''',
            dict(scope.params(), id=row['receipt_id']))
    uses, use_error = _evidence(db, '''SELECT u.revision,u.published_at,s.offer_id,
        s.payload#>>'{book,market_id}' market_id,s.payload#>>'{book,event_id}' native_event_id,
        s.payload#>>'{book,receipts,0,market_slug}' market_locator,
        s.payload#>>'{game_link,sgo_event_id}' reference_game_id,
        s.payload#>>'{game_link,canonical_game_id}' canonical_game_id,
        s.payload#>>'{game_link,status}' matching,s.payload#>>'{game_link,reason}' matching_reason,
        s.payload#>>'{row,side}' side,s.payload#>>'{row,family}' family,s.payload#>>'{row,line}' line,
        s.payload#>>'{book,reason}' book_reason
        FROM public.receipt_audit_use u LEFT JOIN public.native_trading_snapshot s ON s.id=u.revision
        WHERE u.receipts @> ARRAY[%(id)s]::text[] ORDER BY u.published_at DESC,u.revision DESC
        LIMIT %(count)s OFFSET %(offset)s''', dict(scope.params(), id=row['receipt_id']))
    for item in items:
        matching = [use for use in uses[:scope.limit] if item['locator'] in
                    (use['market_id'], use['market_locator'], use['reference_game_id'], use['native_event_id'])]
        if matching:
            if isinstance(item['destinations'], dict):
                item['destinations']['links'] = [*item['destinations'].get('links', []), *matching]
            else:
                item['destinations'] = [*item['destinations'], *matching]
            item['last_stage'] = 'publication'
            if item['disposition'] == 'pending':
                item.update(disposition='accepted', reason=None)
    if row.get('pending_owner') and uses:
        row['last_stage'] = 'publication'
    return (_sections(rows, scope, error, paginate=False),
            _sections(items, scope, item_error), _sections(uses, scope, use_error))


def _paper_outcomes(db, scope, event):
    paper, paper_error = _evidence(db, f'''SELECT t.campaign_id,t.game_id,t.schedule_id,t.target_at,
        %(revision)s::text AS offer_revision,t.decision_read_at,t.decision_committed_at,
        d.state,d.reason,{TRACE_COLUMNS}
        FROM public.paper_t10_trail t {TRACE_JOINS}
        JOIN public.ev_experiment_game g ON g.id=t.game_id
        WHERE (g.provider='sportsgameodds' AND %(event)s IN (g.source_event_id,g.id))
          AND (t.decision_read_at IS NOT NULL AND
            (d.payload->'tickets' @> jsonb_build_array(jsonb_build_object('frozen_quote_id',%(revision)s::text))
             OR (t.offer_revision=%(revision)s AND d.payload#>>'{{board,revision}}'=%(revision)s))
           OR %(revision)s IN (t.window_evidence#>>'{{assessment,example,revision}}',
                t.window_evidence#>>'{{assessment,selected,revision}}',
                t.window_evidence#>>'{{first_assessment,assessment,example,revision}}',
                t.window_evidence#>>'{{first_assessment,assessment,selected,revision}}')
           OR EXISTS (SELECT 1 FROM jsonb_each(t.window_evidence->'reasons') reason
                WHERE reason.value->>'revision'=%(revision)s))
        ORDER BY t.target_at DESC,t.campaign_id,t.game_id,t.schedule_id LIMIT %(count)s OFFSET %(offset)s''',
        dict(revision=scope.revision, event=event, count=scope.limit+1, offset=(scope.page-1)*scope.limit))
    for decision in paper:
        decision['reason'] = _safe_code(decision['reason'])
        project_trace(decision)
    return _sections(paper, scope, paper_error)


def _reverse(db, scope):
    rows, error = _evidence(db, '''SELECT id,offer_id,created_at,
        payload->'book' AS book,payload->'reference' AS reference,payload->'sgo_delivery' AS trigger,
        payload#>>'{row,display,posted_odds}' ask,payload#>>'{row,side}' side,payload#>>'{row,venue}' venue,
        payload#>>'{row,family}' family,payload#>>'{game_link,status}' matching,
        payload#>>'{game_link,sgo_event_id}' AS reference_event
        FROM public.native_trading_snapshot WHERE id=%s''', (scope.revision,))
    if not rows:
        paper = _paper_outcomes(db, scope, scope.game) if scope.game else _sections([], scope)
        return _sections([], scope, error or 'offer_revision_unavailable'), paper, None
    row, = rows
    links = list(inputs(row.pop('book') or {}, row.pop('reference'), row.pop('trigger'), include_revision=True))
    for link in links:
        link['revision'] = row['id']
        if not link['receipt_id']:
            link['reason'] = 'physical_receipt_identity_missing'
    offset = (scope.page-1)*scope.limit
    event = row.pop('reference_event') or scope.game
    paper = _paper_outcomes(db, scope, event) if event else _sections([], scope)
    return _sections(links[offset:offset+scope.limit+1], scope), paper, row


def report(scope, *, connector=connect, state_root=None):
    root = directory(state_root)
    sections = {key: dict(OUTSIDE) for key in ('incoming', 'receipt', 'items', 'uses', 'reverse', 'paper')}
    offer = None
    with inspection(connector) as db:
        db.execute("SET LOCAL jit='off'")
        if scope.receipt:
            sections['receipt'], sections['items'], sections['uses'] = _receipt(db, scope, root)
        elif scope.revision:
            sections['reverse'], sections['paper'], offer = _reverse(db, scope)
        else:
            sections['incoming'] = _incoming(db, scope, root)
        gaps, gap_error = _evidence(db, '''SELECT source,boundary,reason,first_at,last_at,occurrences
            FROM public.receipt_audit_gap WHERE (%s::text IS NULL OR source IN (%s,'all'))
            ORDER BY last_at DESC,source,boundary,reason LIMIT 24''', (scope.source, scope.source))
        coverage, _ = _evidence(db, '''SELECT source,lane,min(received_at) first_retained_at
            FROM public.receipt_audit_native WHERE received_at >= %s
            GROUP BY source,lane ORDER BY source,lane''', (min(scope.start, scope.end-RETENTION),))
        runtime, _ = _evidence(db, 'SELECT heartbeat_at FROM public.data_runtime WHERE singleton', ())
        schema = db.execute('SELECT max(version) version FROM public.schema_migration').fetchone()['version']
    evidence_gaps = list(dict.fromkeys(['historical_receipt_coverage_varies_by_lane',
                    *[section['reason'] for section in sections.values() if section.get('reason')],
                    *[gap['reason'] for gap in gaps], *([gap_error] if gap_error else [])]))
    board = None
    if scope.revision:
        frame = PreparedViews().frame('dashboard', at=datetime.now(timezone.utc))
        visible = any(entry.get('revision') == scope.revision for group in frame.get('rows', ())
                      for entry in (group, *(group.get('other_quotes') or ())))
        board = dict(state='observed' if visible else 'publication_evidence_missing',
                     published_at=frame.get('snapshot_built_at') if visible else None,
                     publication_id=frame.get('snapshot_version') if visible else None)
        evidence_gaps.append('browser_visibility_evidence_unavailable')
        if not visible:
            evidence_gaps.append('board_publication_evidence_missing')
        if any(not row.get('receipt_id') for row in sections['reverse']['rows']):
            evidence_gaps.append('physical_receipt_identity_missing')
    if scope.receipt and any(row.get('unaccounted_count') for row in sections['receipt']['rows']):
        evidence_gaps.append('item_disposition_evidence_missing')
    if scope.receipt and any(row.get('received_at') and
                             row['received_at'] < datetime.now(timezone.utc)-USE_RETENTION
                             for row in sections['receipt']['rows']):
        evidence_gaps.append('forward_index_retention_window')
    return dict(contract=CONTRACT, generated_at=datetime.now(timezone.utc), scope=asdict(scope), schema=schema,
                sections=sections, offer=offer, board=board, evidence_gaps=evidence_gaps, capacity_gaps=gaps,
                coverage=coverage, compact_evidence_hours=RETENTION.total_seconds()/3600,
                book_evidence_minutes={f'{source}.{lane}': minutes
                                       for (source, lane), minutes in BOOK_MINUTES.items()},
                stream_evidence_minutes=STREAM_RETENTION.total_seconds()/60,
                forward_index_minutes=USE_RETENTION.total_seconds()/60,
                health=runtime[0] if runtime else {}, provider_requests=0, scheduled_calculations=0)
