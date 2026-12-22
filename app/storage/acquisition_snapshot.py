"""Durable logical pulls, accepted page membership and atomic scope publication.

No fetch, retry, eviction or reconstruction from nearby timestamps. An event
object returned in a closed explicit-ID request proves returned coverage, not
that every requested book quotes every line or that omissions are withdrawals.
"""
from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4
from hashlib import sha256
import json
import zlib
from psycopg.types.json import Jsonb

from app.collection.current_storage_policy import require_sql_runway
from app.collection.sportsgameodds_transport import ODD_IDS
from app.collection.sportsgameodds_adapter import MAX_EVENTS, MAX_IDENTITY_CHARS
from app.comparison.reference_scope import request_books
from .store import encoded, stamp, hashed

FAMILIES = ('moneyline', 'spread', 'total')
# Membership plus request/return, omission and alias lists, including JSON
# escapes and row overhead. The parser bounds the response independently of
# the requested limit. A failed process releases only its storage lease.
ORDINARY_PAGE_BYTES = 16 * MAX_EVENTS * (6 * MAX_IDENTITY_CHARS + 4) + 4096
ORDINARY_LEASE_METADATA_BYTES = 128
ORDINARY_PAGE_LEASE = timedelta(minutes=2)
# Working discovery and exact-reference reads retain only manifests and
# membership here. Leave a bounded reserve for them if saved research fills up.
# Recovery runway while the oldest retained intake moves to verified archive.
ORDINARY_INTAKE_RESERVE_BYTES = 96 * 1024 * 1024

# Acquisition history predates the safe projection. Match known producer
# values exactly so old exception messages cannot pass as reason codes.
UNCLASSIFIED_FAILURE = 'acquisition_failure_unclassified'
UNEXPECTED_EXPERIMENT_FAILURE = 'experiment_acquisition_unexpected_failure'
PULL_FAILURE_REASONS = frozenset({
    UNCLASSIFIED_FAILURE, UNEXPECTED_EXPERIMENT_FAILURE,
    'background_memory_capacity', 'background_source_busy', 'background_source_capacity',
    'capture_cancelled', 'current_observation_disk_free_floor', 'operational_object_budget',
    'experiment_authority_or_window_closed', 'experiment_causal_clock_order',
    'experiment_checkpoint_event_identity', 'experiment_checkpoint_kind',
    'experiment_checkpoint_persistence_after_deadline', 'experiment_checkpoint_rate_headroom',
    'experiment_checkpoint_window_missed', 'experiment_early_baseline_already_frozen',
    'experiment_early_outside_24h_window', 'experiment_event_not_returned',
    'experiment_future_receipt', 'experiment_original_receipt_unavailable',
    'experiment_rate_window_missed', 'experiment_response_after_deadline',
    'experiment_response_event_scope', 'experiment_response_not_pregame',
    'experiment_schedule_changed', 'experiment_source_event_required',
    'experiment_source_not_initialized', 'experiment_task_not_claimed_or_superseded',
    'protected_tminus10_capture_due', 'protected_original_byte_capacity',
    'protected_original_disk_floor', 'protected_original_entry_capacity',
    'protected_original_manifest_integrity', 'protected_original_payload_integrity',
    'protected_original_storage_unavailable',
    'research_disposition_capacity', 'research_record_capacity',
    'research_retention_capacity', 'research_sql_runway', 'transport_does_not_retain_error_bodies',
    'ordinary_page_storage_already_reserved',
    'sgo_account_object_allowance', 'sgo_account_request_limit', 'sgo_account_reservation_pending',
    'sgo_account_usage_unreconciled', 'sgo_daily_pacing', 'sgo_protected_checkpoint_headroom',
    'sgo_publication_recovered', 'sgo_publication_retries_exhausted', 'sgo_retained_publication_unavailable',
    'sgo_ordinary_account_planning_limit', 'sgo_ordinary_daily_planning_limit', 'sgo_ordinary_turn_expired',
    'sgo_provider_interval_limit', 'sgo_provider_interval_usage_stale',
    'sgo_provider_interval_usage_unreported', 'sgo_provider_rate_limited',
    'collection paused or rate limited', 'collection stopped or source paused',
    'provider page could not be parsed', 'provider request outcome uncertain',
    'provider response unsuccessful', 'response size exceeded', 'sensitive response suppressed',
    'unsupported response encoding',
    'discovery_cursor_closed; moving_scope_omissions_uncertain', 'discovery_cursor_walk_unstable',
    'discovery_page_limit_reached', 'returned_event_outside_collection_window', 'working_surface_only',
    # The ordinary reader also exposes bounded exception class names written
    # by its separate page owner. Unknown historical names use the fallback.
    'AccountAdmissionDelayed', 'ActivityBudgetDelayed', 'CancelledError',
    'DiscoveryScopeMismatch', 'InvalidProviderPage', 'PregameWindowClosed',
    'RejectedCursor', 'RuntimeError', 'TransportFailure', 'ValueError',
})


def pull_failure_reason(reason, *, fallback=UNCLASSIFIED_FAILURE):
    return reason if isinstance(reason, str) and reason in PULL_FAILURE_REASONS else fallback


def _admit(db, size, *, committed=False):
    from app.research.experiment import _admit as admit, _lock
    _lock(db)
    admit(db, size, committed=committed)


def _intake_lock(db):
    # The shared writer lock serializes the one ordinary page with all
    # allocations. Research budgets for this page when it reserves storage.
    from app.research.records import _writer_lock
    _writer_lock(db)


def requested_families(params):
    odds = set(params.get('oddID','').split(','))
    return tuple(family for family,token in (('moneyline','-ml-'),('spread','-sp-'),('total','-ou-'))
                 if any(token in odd for odd in odds))


def coverage(params, family=None):
    books = set(params.get('bookmakerID', '').split(',')) - {''}
    odds = set(params.get('oddID', '').split(',')) - {''}
    required = set(ODD_IDS)
    if family:
        token = {'moneyline':'-ml-','spread':'-sp-','total':'-ou-'}[family]
        required = {odd for odd in required if token in odd}
    effective = set(odds)
    if params.get('includeOpposingOdds') is True:
        for selected in requested_families(params):
            token = {'moneyline':'-ml-','spread':'-sp-','total':'-ou-'}[selected]
            effective.update(odd for odd in ODD_IDS if token in odd)
    return dict(bookmakers=sorted(books), odd_ids=sorted(odds),
        include_alt_lines=params.get('includeAltLines') is True,
        covers_board=set(request_books()) <= books and required <= effective
            and params.get('includeAltLines') is True,
        omissions='not_returned; no_source_withdrawal_inferred')


def start(db, params, *, at, pull_id=None, event=None, started_order=None, late_task=None, ordinary=False):
    """Must commit before dispatch. Ordering is allocated at start, never finish."""
    pull_id = pull_id or str(uuid4())
    scope = {k:v for k,v in params.items() if k != 'cursor'}
    details = dict(event=event) if event else {}
    if ordinary:
        details['ordinary_intake'] = True
    event_ids = sorted(set(params.get('eventIDs', '').split(',')) - {''})
    families = {family: coverage(params, family) for family in requested_families(params)} if event_ids else {}
    size = 256 + 2 * (len(encoded(scope)) + len(encoded(details)))
    size += len(event_ids) * sum(256 + 2 * len(encoded(description)) for description in families.values())
    with db.transaction():
        if late_task:
            from app.research.experiment import _lock, _storage_runway
            _lock(db)
            _storage_runway(db, size)
            prior_scope_bytes = _scope_bytes(db)
        elif ordinary:
            _intake_lock(db)
            require_sql_runway(db, size)
        else:
            _admit(db, size)
        if started_order is None:
            pull = db.execute('''INSERT INTO public.market_pull(pull_id,requested_at,request_scope,state,details)
                VALUES(%s,%s,%s,'in_progress',%s) RETURNING allocation_bytes''',
                (pull_id, at, Jsonb(scope), Jsonb(details))).fetchone()
        else:
            pull = db.execute('''INSERT INTO public.market_pull(pull_id,started_order,requested_at,request_scope,state,details)
                VALUES(%s,%s,%s,%s,'in_progress',%s) RETURNING allocation_bytes''',
                (pull_id,started_order,at,Jsonb(scope),Jsonb(details))).fetchone()
        if families:
            # Coverage describes the request. Expand the same family evidence
            # for every requested event in one statement under the intake lock.
            db.execute('''INSERT INTO public.market_pull_scope
                (pull_id,event_id,family,coverage,state)
                SELECT %s,event_id,family,description,'in_progress'
                FROM unnest(%s::text[]) AS events(event_id)
                CROSS JOIN jsonb_each(%s::jsonb) AS scopes(family,description)''',
                (pull_id, event_ids, Jsonb(families)))
        if late_task:
            # Scope rows can extend a PostgreSQL page, so consume the same
            # charged growth that retention_usage sees while the lock is held.
            charged = pull['allocation_bytes'] + max(0, _scope_bytes(db) - prior_scope_bytes)
            debited = db.execute('''UPDATE public.ev_experiment_game g
                SET late_reserved_bytes=g.late_reserved_bytes-%s
                WHERE g.id=%s AND g.late_reserved_bytes>=%s AND EXISTS(
                    SELECT 1 FROM public.ev_experiment_task t WHERE t.game_id=g.id AND t.checkpoint='late'
                    AND t.state='claimed' AND t.token=%s AND t.schedule_id=g.schedule_id)
                RETURNING g.id''', (charged, late_task['game_id'], charged, late_task['token'])).fetchone()
            if not debited:
                raise ValueError('experiment_authority_or_window_closed')
            _admit(db, 0, committed=True)
    return pull_id


def _scope_bytes(db):
    return db.execute("SELECT pg_total_relation_size('public.market_pull_scope') bytes").fetchone()['bytes']


def begin(db, params, *, at, lease_id=None):
    """Resume only a declared discovery chain's exact accepted next cursor."""
    with db.transaction():
        pull_id = None
        if params.get('cursor'):
            _intake_lock(db)
            scope = {key:value for key,value in params.items() if key != 'cursor'}
            cursor_hash = sha256(params['cursor'].encode()).hexdigest()
            row = db.execute('''SELECT pull_id FROM public.market_pull WHERE state='in_progress'
                AND request_scope=%s AND details->>'next_cursor_hash'=%s
                ORDER BY started_order DESC LIMIT 1''', (Jsonb(scope),cursor_hash)).fetchone()
            if row:
                pull_id = row['pull_id']
        # start() acquires the same shared transaction locks before admitting
        # the manifest. They persist through this outer transaction. A
        # resumed traversal already holds them from the cursor lookup.
        pull_id = pull_id or start(db, params, at=at, ordinary=True)
        if db.execute('''SELECT 1 FROM public.market_pull WHERE state='in_progress'
            AND details ? 'ordinary_page_lease_until'
            AND (details->>'ordinary_page_lease_until')::timestamptz > clock_timestamp() LIMIT 1''').fetchone():
            raise ValueError('ordinary_page_storage_already_reserved')
        # Recheck physical growth after writing scope.
        require_sql_runway(db, ORDINARY_PAGE_BYTES + ORDINARY_LEASE_METADATA_BYTES)
        db.execute('''UPDATE public.market_pull
            SET details=details||jsonb_build_object('ordinary_intake',true,
                'ordinary_page_lease_until',clock_timestamp()+%s,'ordinary_page_lease_id',%s::text)
            WHERE pull_id=%s''', (ORDINARY_PAGE_LEASE, lease_id, pull_id))
    return pull_id


def renew_ordinary_page(db, pull_id, *, lease_id=None):
    """Verify the storage lease again after the financial reservation."""
    with db.transaction():
        _intake_lock(db)
        held = db.execute('''UPDATE public.market_pull
            SET details=details||jsonb_build_object('ordinary_page_lease_until',clock_timestamp()+%s)
            WHERE pull_id=%s AND state='in_progress'
              AND details->>'ordinary_page_lease_id' IS NOT DISTINCT FROM %s
              AND (details->>'ordinary_page_lease_until')::timestamptz > clock_timestamp()
            RETURNING pull_id''', (ORDINARY_PAGE_LEASE, pull_id, lease_id)).fetchone()
        if held:
            require_sql_runway(db, ORDINARY_PAGE_BYTES + ORDINARY_LEASE_METADATA_BYTES)
    return bool(held)


def _membership(page):
    result = dict(event_ids=sorted(event['event_id'] for event in page.events),
                  next_cursor_present=bool(page.next_cursor))
    if (physical := getattr(page, 'physical_event_ids', None)) is not None:
        result['physical_event_ids'] = sorted(physical)
    return result


def receipt_index(page):
    """Carry the exact physical response identity without its body or cursor."""
    return dict(pull_id=page.pull_id, attempt_id=page.attempt_id,
                receipt_sha256=page.receipt_sha256, received_at=page.received_at,
                membership=_membership(page),
                next_cursor_hash=sha256(page.next_cursor.encode()).hexdigest() if page.next_cursor else None)


def _accept_receipt(db, receipt, *, final_details=None, ordinary=False, committed=False, release_lease=False):
    if ordinary:
        lock = _intake_lock
    else:
        from app.research.experiment import _lock as lock, _admit as admit

    pull_id, attempt_id = receipt['pull_id'], receipt['attempt_id']
    digest, received_at = receipt['receipt_sha256'], receipt['received_at']
    if not pull_id or not attempt_id or not received_at:
        raise ValueError('acquisition_membership_unverified')
    membership = receipt['membership']
    with db.transaction():
        lock(db)
        previous = db.execute('''SELECT receipt_sha256,received_at,membership FROM public.market_pull_receipt
            WHERE pull_id=%s AND attempt_id=%s''', (pull_id, attempt_id)).fetchone()
        if previous:
            if (previous['receipt_sha256'] != digest
                    or previous['received_at'] != stamp(received_at) or previous['membership'] != membership):
                raise ValueError('acquisition_response_membership_contradictory')
            return False
        if release_lease:
            released = db.execute('''UPDATE public.market_pull
                SET details=details-'ordinary_page_lease_until'-'ordinary_page_lease_id'
                WHERE pull_id=%s AND state='in_progress'
                  AND details->>'ordinary_page_lease_id' IS NOT DISTINCT FROM %s
                  AND (details->>'ordinary_page_lease_until')::timestamptz > clock_timestamp()
                RETURNING pull_id''', (pull_id, receipt.get('ordinary_page_lease_id'))).fetchone()
            if released is None:
                raise ValueError('ordinary_page_storage_reservation_expired')
        cursor_mark = dict(next_cursor_hash=receipt['next_cursor_hash'])
        details_bytes = len(encoded(final_details)) * 2 + 256 if final_details else 0
        if ordinary:
            details_bytes += len(encoded(cursor_mark)) + 16
        size = 2 * len(encoded(membership)) + 256 + details_bytes
        if ordinary:
            require_sql_runway(db, size)
        else:
            admit(db, size, committed=committed)
        db.execute('''INSERT INTO public.market_pull_receipt
            (pull_id,attempt_id,receipt_sha256,received_at,membership) VALUES(%s,%s,%s,%s,%s)''',
            (pull_id, attempt_id, digest, received_at, Jsonb(membership)))
        db.execute('''UPDATE public.market_pull SET details=details||%s WHERE pull_id=%s AND state='in_progress' ''',
            (Jsonb(cursor_mark), pull_id))
    return True


def accept(db, page, *, committed=False):
    """Store the child ledger attempt and exact accepted response membership."""
    _accept_receipt(db, receipt_index(page), committed=committed)


def accept_working_receipt(db, receipt, *, checkpoint=False, retrieval=None, evidence=None):
    """Index an admitted working receipt and settle its ordinary reservation."""
    from app.collection.odds_http import BudgetStop

    pull_id = receipt['pull_id']
    with db.transaction():
        if checkpoint:
            # A checkpoint can spend ordinary runway on its working receipt
            # without charging its research manifest or saved body to that pool.
            witness = dict(working_receipt_attempt=receipt['attempt_id'])
            _accept_receipt(db, receipt, final_details=witness, ordinary=True)
            db.execute('''UPDATE public.market_pull SET details=details||%s
                WHERE pull_id=%s AND details->>'working_receipt_attempt' IS DISTINCT FROM %s''',
                (Jsonb(witness), pull_id, receipt['attempt_id']))
            return
        details = dict(reason='working_surface_only', event_retrieval=retrieval) if retrieval is not None else None
        if details and evidence and retrieval.get('requested_event_ids'):
            # Account for the summary in the same admission as the original membership.
            # Never extend the pre-dispatch page reservation or alter receipt equality.
            candidate = dict(details, reference_evidence=evidence)
            if 2 * (len(encoded(receipt['membership'])) + len(encoded(candidate))) + 1024 <= ORDINARY_PAGE_BYTES:
                details = candidate
        try:
            indexed = _accept_receipt(db, receipt, final_details=details, ordinary=True, release_lease=True)
        except (ValueError, BudgetStop) as error:
            # The nested transaction restored the lease. Retry only the local
            # admission without the optional summary, with all guards intact.
            if (not details or 'reference_evidence' not in details
                    or str(error) not in ('research_sql_runway', 'current_observation_disk_free_floor')):
                raise
            del details['reference_evidence']
            indexed = _accept_receipt(db, receipt, final_details=details, ordinary=True, release_lease=True)
        if indexed and details is not None:
            finish(db, pull_id, 'partial', details=details)


def accept_ordinary_page(db, page, retrieval):
    accept_working_receipt(db, receipt_index(page), retrieval=retrieval)


def reject_ordinary_page(db, page, *, reason, followed_cursor, lease_id=None):
    """Record the paid response identity without granting accepted membership."""
    response = dict(attempt_id=page.attempt_id, receipt_sha256=page.receipt_sha256,
                    received_at=page.received_at, returned_events=len(page.events))
    from .sgo_receipt_audit import record

    with db.transaction():
        _intake_lock(db)
        if not owns_ordinary_page(db, page.pull_id, lease_id):
            return
        finish(db, page.pull_id, 'partial' if followed_cursor else 'refused',
               details=dict(reason=reason, rejected_response=response))
        record(db, receipt_index(page), rejected=pull_failure_reason(reason))


def owns_ordinary_page(db, pull_id, lease_id):
    """Check lease ownership while holding the shared storage admission lock."""
    return db.execute("""SELECT 1 FROM public.market_pull WHERE pull_id=%s AND state='in_progress'
        AND details ? 'ordinary_page_lease_until'
        AND details->>'ordinary_page_lease_id' IS NOT DISTINCT FROM %s""",
        (pull_id, lease_id)).fetchone() is not None


def finish(db, pull_id, state, *, details=None):
    if state not in ('complete','partial','failed','cancelled','refused'):
        raise ValueError('invalid_acquisition_terminal_state')
    with db.transaction():
        db.execute('''UPDATE public.market_pull SET state=%s,details=(details-'ordinary_page_lease_until'-'ordinary_page_lease_id')||%s
            WHERE pull_id=%s AND state='in_progress' ''', (state,Jsonb(details or {}),pull_id))
        db.execute('''UPDATE public.market_pull_scope SET state=%s WHERE pull_id=%s
            AND state='in_progress' ''', (state,pull_id))


def record_timing(db, pull_id, stage):
    db.execute('''UPDATE public.market_pull
        SET details=jsonb_set(details, ARRAY['timings',%s], to_jsonb(clock_timestamp()))
        WHERE pull_id=%s''', (stage, pull_id))


def observe_checkpoint_commit(db, pull_id, *, checkpoint_id, game_id, schedule_id, target_at, deadline_at):
    """Pin a post-commit bound to the exact accepted SGO receipt and checkpoint."""
    row = db.execute('''WITH accepted AS (
        SELECT p.pull_id, r.attempt_id, r.receipt_sha256, r.received_at,
               checkpoint.recorded_at
        FROM public.market_pull p
        JOIN public.market_pull_receipt r USING (pull_id)
        JOIN public.ev_experiment_record checkpoint ON checkpoint.id=%(checkpoint_id)s
        JOIN public.ev_experiment_game g ON g.id=checkpoint.game_id
        WHERE p.pull_id=%(pull_id)s AND p.state IN ('complete','partial')
          AND p.request_scope->>'eventIDs'=g.source_event_id
          AND r.membership->'event_ids'=jsonb_build_array(g.source_event_id)
          AND p.details->>'attempt_id'=r.attempt_id
          AND p.details->>'receipt_sha256'=r.receipt_sha256
          AND g.id=%(game_id)s AND checkpoint.kind='checkpoint' AND checkpoint.checkpoint='late'
          AND p.details#>>'{checkpoint_identity,id}'=checkpoint.id
          AND p.details#>>'{checkpoint_identity,schedule_id}'=%(schedule_id)s
          AND (checkpoint.payload#>>'{summary,target_at}')::timestamptz=%(target_at)s
          AND (checkpoint.payload#>>'{summary,deadline_at}')::timestamptz=%(deadline_at)s
          AND (p.details#>>'{timings,checkpoint_recorded_at}')::timestamptz=checkpoint.recorded_at
    ), pinned AS (
        INSERT INTO public.ev_experiment_checkpoint_commit
            (checkpoint_id,game_id,schedule_id,target_at,deadline_at,checkpoint_recorded_at,
             pull_id,attempt_id,receipt_sha256,received_at,commit_observed_at)
        SELECT %(checkpoint_id)s,%(game_id)s,%(schedule_id)s,%(target_at)s,%(deadline_at)s,
               recorded_at,pull_id,attempt_id,receipt_sha256,received_at,statement_timestamp()
        FROM accepted
        ON CONFLICT (checkpoint_id) DO NOTHING
        RETURNING pull_id,commit_observed_at
    )
    UPDATE public.market_pull p
    SET details=jsonb_set(details, '{timings,commit_observed_at}', to_jsonb(pinned.commit_observed_at))
    FROM pinned WHERE p.pull_id=pinned.pull_id RETURNING p.pull_id''',
        dict(pull_id=pull_id, checkpoint_id=checkpoint_id, game_id=game_id, schedule_id=schedule_id,
             target_at=stamp(target_at), deadline_at=stamp(deadline_at))).fetchone()
    return row is not None


def selected_sportsbook_price(reference, side):
    """The original quote for the selected side of the saved reference pair."""
    if not side or not reference.get('book') or reference.get('selected_outcome') != side:
        return None
    prices = [quote.get('price_american') for quote in (reference.get('prices') or ())
              if quote.get('side') == side and quote.get('venue') == reference['book']]
    return prices[0] if len(prices) == 1 else None


def compact_snapshot(snapshot, pull_id, family=None):
    """SQL ranking facts, with full evidence stored once in compressed form."""
    result = {key:value for key,value in snapshot.items()
              if key not in ('offers','references','raw_quotes')}
    offers = []
    for value in snapshot['offers']:
        record = value['record']
        meta = record.get('comparison_source_metadata') or {}
        item = {key:value[key] for key in ('main','reason') if key in value}
        item['record'] = dict(market_identity={key:record['market_identity'][key] for key in ('family','period')},
            quote={key:record['quote'][key] for key in ('venue','state','times')},
            comparison_source_metadata={key:meta[key] for key in ('provider_bookmaker_id','acquisition') if key in meta})
        from .market_board import offer
        display = offer(snapshot,value,pull_id,for_projection=True)
        if outcome_key := display.pop('dashboard_outcome_key', None):
            item['dashboard_outcome_key'] = outcome_key
        for key in ('normalized_record','calculation_payload','fee_input','source_input'):
            display.pop(key,None)
        if display.get('reference'):
            reference = display['reference']
            if display['calculation']['net_ev_ratio'] is not None:
                price = selected_sportsbook_price(reference, display.get('side'))
                if price is not None:
                    display['reference_price_american'] = price
            display['reference'] = {key:reference[key] for key in
                ('book','probability','fair_odds','selection_policy','trusted_book_count') if key in reference}
        item['display_offer'] = display
        # A full offer already hashes the same exact inputs for its display
        # revision. Compact or previously versioned input keeps its own path.
        item['evidence_revision'] = (hashed([pull_id,value]) if value.get('evidence_revision') or value.get('display_offer')
                                     else display['revision'])
        payload = value.get('calculation_payload')
        if payload:
            small = {key:payload[key] for key in ('id','input_revision','version','display','fee_mode') if key in payload}
            small['raw'] = dict(net_ev=(payload.get('raw') or {}).get('net_ev'))
            if payload.get('reference'):
                small['reference'] = {key:payload['reference'][key] for key in
                    ('book','probability','selection_policy','trusted_book_count') if key in payload['reference']}
                prices = payload['reference'].get('required_input_prices', payload['reference'].get('prices',[]))
                small['reference_source_times'] = list(dict.fromkeys(price.get('source_at') for price in prices))
            acquisition = payload.get('acquisition')
            if acquisition:
                witnesses = {hashed(proof):proof for proof in acquisition.get('required_inputs', [])}
                small['acquisition'] = dict(acquisition, required_inputs=list(witnesses.values()))
            item['calculation_payload'] = small
        offers.append(item)
    if family is not None:
        offers = [item for item in offers if item['record']['market_identity']['family'] == family]
    return dict(result, offers=offers, compact=True)


@dataclass(frozen=True)
class PreparedPublication:
    body: bytes
    digest: str
    raw_bytes: int
    scope_rows: dict
    allocation_bytes: int


def prepare_publication(page, snapshot, *, details=None):
    """Encode the exact witness once and estimate its complete SQL allocation."""
    raw = encoded(snapshot)
    body = zlib.compress(raw, level=6)
    projection = compact_snapshot(snapshot, page.pull_id)
    params = page.request_scope or {}
    scope_rows = {family: (encoded(coverage(params, family)), encoded(dict(projection, offers=[
        offer for offer in projection['offers'] if offer['record']['market_identity']['family'] == family])))
        for family in requested_families(params)}
    membership = _membership(page)
    allocation = len(body) + 256 + len(encoded(membership)) * 2 + len(encoded(details or {})) * 2 + 1024
    for scope_coverage, scope_snapshot in scope_rows.values():
        allocation += 256 + 2 * (len(scope_snapshot) + len(scope_coverage))
    return PreparedPublication(body, sha256(raw).hexdigest(), len(raw), scope_rows, allocation)


def store_evidence(db, pull_id, snapshot, *, prepared=None, committed=False):
    """Write one canonical compressed witness; callers own the publication tx."""
    if prepared is None:
        raw = encoded(snapshot)
        body, digest, raw_bytes = zlib.compress(raw, level=6), sha256(raw).hexdigest(), len(raw)
    else:
        body, digest, raw_bytes = prepared.body, prepared.digest, prepared.raw_bytes
    _admit(db, len(body)+256, committed=committed)
    db.execute('''INSERT INTO public.market_pull_evidence(pull_id,body,sha256,raw_bytes)
        VALUES(%s,%s,%s,%s)''', (pull_id,body,digest,raw_bytes))
    return len(body)


class SnapshotEvidenceUnavailable(ValueError):
    """The exact archived normalized snapshot cannot be verified or read."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason if reason in {
            'market_snapshot_evidence_missing', 'market_snapshot_evidence_capacity',
            'market_snapshot_evidence_integrity', 'market_snapshot_evidence_structure',
        } else 'market_snapshot_evidence_unavailable'


def _snapshot_body(db, pull_id):
    row = db.execute('SELECT body,sha256,raw_bytes FROM public.market_pull_evidence WHERE pull_id=%s',
                     (pull_id,)).fetchone()
    if row is None:
        from .market_evidence_archive import read

        row = read(db, pull_id)
        if row is None:
            raise SnapshotEvidenceUnavailable('market_snapshot_evidence_missing')
    return decode_snapshot_body(row)


def decode_snapshot_body(row):
    from app.research.records import EVIDENCE_RESPONSE_BYTE_CAP
    if not 0 < row['raw_bytes'] <= EVIDENCE_RESPONSE_BYTE_CAP:
        raise SnapshotEvidenceUnavailable('market_snapshot_evidence_capacity')
    decoder = zlib.decompressobj()
    try:
        body = decoder.decompress(bytes(row['body']), row['raw_bytes']+1)
    except zlib.error as error:
        raise SnapshotEvidenceUnavailable('market_snapshot_evidence_integrity') from error
    if (len(body) != row['raw_bytes'] or not decoder.eof or decoder.unused_data
            or sha256(body).hexdigest() != row['sha256']):
        raise SnapshotEvidenceUnavailable('market_snapshot_evidence_integrity')
    return body


def snapshot_offers(db, pull_id):
    """Yield offers from verified canonical JSON without building the full snapshot."""
    document = _snapshot_body(db, pull_id).decode()
    decoder = json.JSONDecoder()
    if not document.startswith('{'):
        raise ValueError('market_snapshot_evidence_structure')
    cursor = 1
    # Evidence is always written by encoded(), without separator whitespace.
    while document[cursor] != '}':
        key, end = decoder.raw_decode(document, cursor)
        if document[end] != ':':
            raise ValueError('market_snapshot_evidence_structure')
        cursor = end + 1
        if key == 'offers':
            if document[cursor] != '[':
                raise ValueError('market_snapshot_evidence_structure')
            cursor += 1
            while document[cursor] != ']':
                value, end = decoder.raw_decode(document, cursor)
                yield value
                if document[end] == ']':
                    return
                if document[end] != ',':
                    raise ValueError('market_snapshot_evidence_structure')
                cursor = end + 1
            return
        _, cursor = decoder.raw_decode(document, cursor)
        if document[cursor] != ',':
            break
        cursor += 1
    raise ValueError('market_snapshot_evidence_structure')


def read_snapshot(db, pull_id, family=None):
    """Read immutable canonical evidence, verifying its bounded byte identity."""
    body = _snapshot_body(db, pull_id)
    try:
        snapshot = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SnapshotEvidenceUnavailable('market_snapshot_evidence_structure') from error
    if family is not None:
        snapshot = dict(snapshot,
            offers=[offer for offer in snapshot['offers'] if offer['record']['market_identity']['family'] == family],
            references=[entry for entry in snapshot['references'] if entry['facts']['market'] == family],
            raw_quotes=[quote for quote in snapshot['raw_quotes'] if quote['market'] == family])
    return snapshot


def publish(db, page, snapshot, *, details=None, prepared=None, committed=False):
    """Accepted membership, snapshot and calculation bindings publish together."""
    pull_id = page.pull_id
    if not pull_id or not page.attempt_id or not page.received_at:
        raise ValueError('acquisition_membership_unverified')
    params = page.request_scope or {}
    expected = set(params.get('eventIDs', '').split(',')) - {''}
    returned = {event['event_id'] for event in page.events}
    # Cursor pagination enumerates Events, not partial odds inside an Event.
    # Returning the sole explicit requested Event closes this relevant scope,
    # even when SGO supplies its documented redundant nextCursor. Broader
    # moving discovery walks still cannot establish omission authority.
    closed = (len(expected) == 1 and returned == expected
              and not page.conflicting_alternate_lines and not page.ignored_bookmaker_groups)
    state = 'complete' if closed else 'partial'
    prepared = prepared or prepare_publication(page, snapshot, details=details)
    with db.transaction():
        _admit(db, prepared.allocation_bytes, committed=committed)
        accept(db, page, committed=committed)
        store_evidence(db, pull_id, snapshot, prepared=prepared, committed=committed)
        source = snapshot['source_event']
        for family, (scope_coverage, market_snapshot) in prepared.scope_rows.items():
            db.execute('''INSERT INTO public.market_pull_scope
                (pull_id,event_id,family,coverage,state,snapshot) VALUES(%s,%s,%s,%s,%s,%s)
                ON CONFLICT(pull_id,event_id,family,period) DO UPDATE SET
                  state=excluded.state,snapshot=excluded.snapshot
                WHERE market_pull_scope.state='in_progress' ''',
                (pull_id,source['event_id'],family,Jsonb(scope_coverage,dumps=bytes),state,
                 Jsonb(market_snapshot,dumps=bytes)))
        db.execute('''UPDATE public.market_pull SET state=%s,details=details||%s
            WHERE pull_id=%s AND state='in_progress' ''', (state,Jsonb(details or {}),pull_id))
    return state
