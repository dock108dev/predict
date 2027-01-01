"""Direct current-row SQL ingress and bounded ordinary lifecycle status."""
import asyncio
from copy import deepcopy
from pathlib import Path
from time import monotonic
from psycopg.errors import LockNotAvailable
from app.storage.current_games import utc
from app.storage.store import connect,Store
from .current_storage_policy import SQL_BYTE_CAP,sql_usage,require_disk_space
from .sportsgameodds_adapter import LEAGUES, MAX_EVENTS, SGO_PAGE_ADMITTED


class NativeAdmissionError(ValueError):
    """Bounded native identity diagnostics, never provider bodies or credentials."""
    def __init__(self, code, diagnostic):
        super().__init__(code)
        self.diagnostic=dict(diagnostic,reason_code=code)


class SgoCurrentRowsBusy(LockNotAvailable):
    """The sportsbook writer rolled back before it could acquire current rows."""


class _SgoPreparation:
    """One paid command. Only reusable before the SQL writer takes its turn."""

    def __init__(self):
        self.fingerprint = self.prepared = None
        self.preflight = None

    def measure(self, row):
        from hashlib import sha256
        from app.dashboard.current_contract import canonical_chunks

        size, digest = 0, sha256()
        for chunk in canonical_chunks(row, record_depth=2):
            data = chunk.encode()
            size += len(data)
            digest.update(data)
        if self.fingerprint is not None and self.fingerprint != digest.digest():
            raise ValueError('sgo_page_changed_during_retry')
        self.fingerprint = digest.digest()
        return size


def wait_for_current_rows():
    from app.storage.current_rows import LOCK

    with connect() as db, db.transaction():
        db.execute('SELECT pg_advisory_xact_lock(%s)', (LOCK,))


def native_identity(book, source, candidate, index, total):
    import re
    def identifier(value):
        return value if isinstance(value,str) and re.fullmatch(r'[A-Za-z0-9_:.+/-]{1,256}',value) else None
    ref=book['raw']['ref']
    return dict(source=source,event_id=identifier(ref.get('event_id')),market_id=identifier(ref.get('market_id')),
        book_venue=ref.get('venue') if ref.get('venue') in ('kalshi','polymarket_us') else None,
        catalog_generation=candidate.generation if type(candidate.generation) is int else identifier(candidate.generation),batch_index=index,batch_size=total,
        sync=book.get('sync') if book.get('sync') in ('synchronized','unsynchronized','resyncing','unknown') else 'invalid',
        state=book.get('state') if book.get('state') in ('active','unknown','closed','paused','settled') else 'invalid',
        quantity_unit=book.get('quantity_unit') if book.get('quantity_unit') in ('contracts','usd') else 'invalid',
        outcome_ids=[identifier(o.get('outcome_id')) for o in book['outcomes']][:16],
        source_at=identifier(book['raw'].get('exchange_at')),received_at=identifier(book['raw'].get('received_at')),
        sequence=identifier(book.get('sequence')))



def normalize_storage_batch(catalog, images, at, prepare_records, *, detached=False):
    from app.comparison.combined_native import normalize
    records,errors=normalize(catalog,images,at=at,include_missing=True,owned=True)
    if prepare_records:
        from app.storage.current_rows import prepare
        batch_events={} if detached else None
        records=[prepare(record,batch_events=batch_events) for record in records]
    return records,errors


def normalize_current(catalog, books, *, at, revoked=None, executor=None, current_images=None, prepare_records=False):
    """Normalize the complete roster in bounded, independent instrument chunks."""
    inventory=catalog['record']['value']['inventory']
    indexed={}
    for envelope in books:
        for obs in envelope['record']['value']['observations']:
            ref=obs['book']['raw']['ref']
            indexed.setdefault((ref['event_id'],ref['market_id']),[]).append(envelope)
    records=[];errors=[]
    for start in range(0,len(inventory['markets']),256):
        if revoked is not None and revoked.is_set():raise asyncio.CancelledError()
        markets=inventory['markets'][start:start+256]
        events={m['event_id'] for m in markets}
        selected=dict(inventory,markets=markets,events=[e for e in inventory['events'] if e['id'] in events])
        part=dict(catalog,record=dict(catalog['record'],value=dict(catalog['record']['value'],inventory=selected)))
        images=[b for m in markets for b in indexed.get((m['event_id'],m['id']),[])]
        if current_images is not None:
            source=catalog['record']['source']
            for market in markets:
                key=(source,market['event_id'],market['id'])
                if key not in current_images:continue
                observation=current_images[key]
                images.append(dict(id='transient-current-book',record=dict(
                    retained_at=observation['book']['raw']['received_at'],value=dict(observations=[observation]))))
        if executor is None:rows,excluded=normalize_storage_batch(part,images,at,prepare_records)
        else:
            # Only detached public metadata/images cross this CPU boundary. The
            # serialized parent retains SQL, cancellation and publication authority.
            rows,excluded=executor.submit(normalize_storage_batch,part,images,at,prepare_records,detached=True).result()
            if revoked is not None and revoked.is_set():raise asyncio.CancelledError()
        records.extend(rows);errors.extend(excluded[:max(0,200-len(errors))])
    return records,errors


def utc_between(start,now,end):
    from app.storage.store import exact_time
    return exact_time(start)<=exact_time(now) and (end is None or exact_time(now)<exact_time(end))


def validate_sgo_page(row):
    """Bind all product and reference facts to the same bounded page receipt."""
    import re
    digest, scopes = row.get('receipt_sha256'), row.get('event_scopes')
    if (row.get('source') != 'sportsgameodds' or row.get('complete_venues') != [] or 'raw_payload' in row
            or not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest)
            or not isinstance(scopes, dict) or not 1 <= len(scopes) <= MAX_EVENTS
            or any(not isinstance(event_id, str) or not event_id or len(event_id) > 256
                   or not isinstance(league, str) or league not in LEAGUES for event_id, league in scopes.items())):
        raise ValueError('sgo_reference_scope_invalid')
    from app.storage.current_rows import contract_id
    from app.storage.sportsgameodds_reference import offer_quote_link
    try:
        receipt = row.get('receipt_index')
        if receipt is not None and (receipt['receipt_sha256'] != digest
                or receipt['received_at'] != row['received_at']
                or not scopes.keys() <= set(receipt['membership']['event_ids'])):
            raise ValueError('sgo_page_identity_mismatch')
        for record in row['records']:
            quote = record['quote']
            event = record['event']
            if (quote['source']['provider'] != 'sportsgameodds'
                    or quote['source']['native_event_id'] != event['id']
                    or scopes.get(event['id']) != event['competition']
                    or quote['times']['received_at'] != row['received_at']
                    or quote['provenance']['sha256'] != digest):
                raise ValueError('sgo_page_identity_mismatch')
        members = {event_id: [] for event_id in scopes}
        references = {}
        for reference in row['sgo_reference_rows']:
            facts = reference['facts']
            if (facts['provider'] != 'sportsgameodds' or facts['event_id'] != reference['event_id']
                    or scopes.get(facts['event_id']) != facts['league'] or facts['receipt_sha256'] != digest
                    or facts['received_at'] != row['received_at'] or reference['id'] in references):
                raise ValueError('sgo_page_identity_mismatch')
            references[reference['id']] = reference
            members[reference['event_id']].append([reference['id'], reference['revision']])
        links = {contract_id(record): offer_quote_link(record, references)
                 for record in row['records']}
        if len(links) != len(row['records']):
            raise ValueError('sgo_page_duplicate_offer')
        frames = row['sgo_event_frames']
        if not isinstance(frames, list) or len(frames) != len(scopes):
            raise ValueError('sgo_page_identity_mismatch')
        frame_ids = set()
        for frame in frames:
            facts = frame['facts']
            event_id = frame['event_id']
            if (event_id in frame_ids or event_id not in scopes
                    or facts['provider'] != 'sportsgameodds' or facts['event_id'] != event_id
                    or (facts.get('event_context') is not None and facts['event_context']['league'] != scopes[event_id])
                    or facts['receipt_sha256'] != digest or facts['received_at'] != row['received_at']
                    or facts['members'] != sorted(members[event_id])):
                raise ValueError('sgo_page_identity_mismatch')
            frame_ids.add(event_id)
        if frame_ids != set(scopes):
            raise ValueError('sgo_page_identity_mismatch')
        return links
    except (KeyError, TypeError):
        raise ValueError('sgo_page_identity_mismatch') from None


def prepare_sgo_current(records):
    """Reuse only byte-identical event facts inside one validated page."""
    from app.storage.current_rows import prepare
    from app.storage.store import encoded

    witnesses, batch, prepared = {}, {}, {}
    for record in records:
        event = record['event']
        shared = witnesses.setdefault(encoded(event), event)
        prepared[id(record)] = prepare(dict(record, event=shared), batch_events=batch)
    return prepared


class DatabaseIngressSink:
    """Commit source rows before attempting their recoverable local projections."""
    acknowledgment='saved-current-row-transaction'
    def __init__(self,store,config,*,process_normalization=False):
        from app.dashboard.session_projection import SessionProjection
        from .current_book_images import CurrentBookImages
        self.reducer=SessionProjection();self.reducer.bulk_current=True;self.store=store;self.config=config
        self.reducer.books=CurrentBookImages()
        self.sequence=0;self.metrics=dict(admitted_observations=0,rejected_observations=0)
        self.exclusions=[];self.error=None;self.error_details=None
        self.normalizer=None
        from threading import Event, Lock
        self.normalizer_lock=Lock()
        self.sgo_monitor_admission_idle = Event()
        self.sgo_monitor_admission_idle.set()
        self.sgo_calculation_wake = None
        self.native_reference_wake = None
        self.process_normalization=process_normalization
        self._catalog_index_owner=None
        self._catalog_indexes=None

    def catalog_indexes(self,inventory):
        """Share immutable lookup structure for exactly one adopted catalog.

        Price commits replace book entries, not inventory. Catalog adoption
        replaces inventory, invalidating all event and market lookup references.
        Concurrent preparation keeps its own returned pair, even on replacement.
        """
        with self.normalizer_lock:
            if self._catalog_index_owner is not inventory:
                indexes=({(s,m['event_id'],m['id']):m for s,c in inventory.items() for m in c['markets']},
                         {(s,e['id']):e for s,c in inventory.items() for e in c['events']})
                self._catalog_indexes=indexes
                self._catalog_index_owner=inventory
            return self._catalog_indexes

    def normalization_executor(self):
        with self.normalizer_lock:
            if self.normalizer is None:
                from concurrent.futures import ProcessPoolExecutor
                from multiprocessing import get_context
                self.normalizer=ProcessPoolExecutor(max_workers=2,mp_context=get_context('spawn'))
            return self.normalizer

    def precompute_books(self,source,books,revoked):
        """CPU-only preparation from immutable generation-bound catalog inputs."""
        base=self.reducer
        inventory=base.inventory.get(source)
        if inventory is None:return None  # Ordinary admission supplies the error.
        selected={(b['raw']['ref']['event_id'],b['raw']['ref']['market_id']) for b in books}
        market_index,event_index=self.catalog_indexes(base.inventory)
        markets=[market_index[(source,eid,mid)] for eid,mid in sorted(selected) if (source,eid,mid) in market_index]
        events={m['event_id'] for m in markets}
        part=dict(inventory,markets=markets,events=[event_index[(source,eid)] for eid in sorted(events) if (source,eid) in event_index])
        catalog=dict(id='transient-current-catalog',record=dict(source=source,value=dict(inventory=part)))
        images=[dict(id='transient-current-book',record=dict(retained_at=b['raw']['received_at'],
            value=dict(observations=[dict(type='prediction_book',source=source,book=b,
                observed_at=b['raw']['received_at'],packets=[])]))) for b in books]
        at=utc()
        from app.storage.store import exact_time
        records,errors=normalize_current(catalog,images,at=at,revoked=revoked,
            executor=self.normalization_executor(),prepare_records=True)
        future=[r['event']['scheduled_start'] for r in records
                if exact_time(r['event']['scheduled_start'])>exact_time(at)]
        return dict(generation=base.generation,source=source,records=records,errors=errors,
            prepared_at=at,next_phase_at=min(future,key=exact_time) if future else None)

    def close(self):
        if self.normalizer is not None:
            self.normalizer.shutdown(wait=True,cancel_futures=True)
            self.normalizer=None

    def commit(self,row,states):
        if row['type'] == 'sgo_receipt_only':
            return self.accept_receipt_only(row, revoked=None)
        return self.finish(self.prepare(row,states), states)

    async def commit_async(self,row,states,revoked,*,precomputed=None,ingress_timing=None):
        from .background_work import ingress_thread
        from psycopg.errors import DeadlockDetected, SerializationFailure, QueryCanceled
        retries = 0
        receipt = row.get('receipt_sha256') if isinstance(row, dict) and row.get('source')=='sportsgameodds' else None
        receipt_only = isinstance(row, dict) and row.get('type') == 'sgo_receipt_only'
        monitor_receipt = receipt and row.get('collection_mode') == 'monitor'
        if receipt and row['type'] == 'current_aggregate_records':
            precomputed = _SgoPreparation()
        submission = monotonic() if receipt else None
        yielded_current_rows = False
        retry_seconds = retry_backoff_seconds = 0.0
        retry_attempts = []
        if monitor_receipt and row['type'] == 'current_aggregate_records':
            # No SQL state is needed to validate and encode the immutable
            # page. Native writers can still finish books during this work.
            # Take priority before the first database read and keep it on retry.
            if revoked.is_set():
                raise asyncio.CancelledError()
            await ingress_thread(self._prepare, row, states, revoked,
                                 precomputed=precomputed, inputs_only=True)
        if monitor_receipt:
            # Keep the settled receipt's turn across rollbacks. Active native
            # transactions and protected Experiment work use their own locks.
            self.sgo_monitor_admission_idle.clear()
        try:
            while True:
                if revoked.is_set():raise asyncio.CancelledError()
                attempt_started = monotonic() if receipt else None
                try:
                    options = dict(precomputed=precomputed) if precomputed is not None else {}
                    if receipt and not yielded_current_rows:
                        options['yield_current_rows'] = True
                    if receipt_only:
                        return await ingress_thread(self.accept_receipt_only, row, revoked)
                    prepared = await ingress_thread(self.prepare, row, states, revoked, **options)
                    break
                except (LockNotAvailable, DeadlockDetected, SerializationFailure, QueryCanceled) as exc:
                    if isinstance(exc, QueryCanceled):
                        # PostgreSQL rolled back the entire native image or SGO
                        # page. Give that same receipt one more admission attempt.
                        retryable = (row.get('type') in ('prediction_book', 'prediction_books')
                                     or receipt_only or row.get('type') == 'current_aggregate_records'
                                     and row.get('source') == 'sportsgameodds')
                        if retries or not retryable or revoked.is_set():
                            raise
                    if receipt and retries > int(yielded_current_rows) and not row.get('checkpoint_receipt'):
                        # Return the settled page to its owner after one SQL
                        # retry. Keep protection and cooldown outside this lock.
                        raise
                    from app.diagnostics import failure
                    failure(__name__, 'current_ingress_transaction_retry', exc)
                    retries += 1
                    if not receipt_only:
                        self.metrics['rejected_observations'] -= 1  # rolled back and pending, not rejected
                    self.metrics.update(transaction_retries=self.metrics.get('transaction_retries',0)+1,
                        admission_state='retrying',retry_reason=type(exc).__name__)
                    if receipt:
                        failed = self.metrics.get('preparation', {})
                        elapsed = monotonic()-attempt_started
                        retry_seconds += elapsed
                        retry_attempts = (retry_attempts + [dict(reason=type(exc).__name__, seconds=elapsed,
                            phase=failed.get('phase'), timings=failed.get('timings', {}))])[-4:]
                        backoff_started = monotonic()
                    if isinstance(exc, SgoCurrentRowsBusy):
                        # The paid receipt has not touched SQL state yet. Let
                        # native publication use its independent lock once.
                        # Reentry queues behind Current while owning publication
                        # so sustained contention cannot keep passing the receipt.
                        yielded_current_rows = True
                        if monitor_receipt:
                            self.sgo_monitor_admission_idle.set()
                        try:
                            await ingress_thread(wait_for_current_rows)
                        except LockNotAvailable:
                            await asyncio.sleep(min(retries * .1, 2))
                        finally:
                            if monitor_receipt:
                                self.sgo_monitor_admission_idle.clear()
                    else:
                        await asyncio.sleep(min(retries * .1, 2))
                    if receipt:
                        retry_backoff_seconds += monotonic()-backoff_started
        finally:
            if monitor_receipt:
                self.sgo_monitor_admission_idle.set()
            self.metrics.update(admission_state='receiving',retry_reason=None)
        samples = self.metrics.get('recent_sgo_preparations', []) if receipt else []
        sample = samples[-1] if samples and samples[-1]['receipt_sha256']==receipt else None
        if sample is not None:
            sample.update(ingress_timing or {}, transaction_retries=retries, retry_attempts=retry_attempts,
                          retry_seconds=retry_seconds, retry_backoff_seconds=retry_backoff_seconds,
                          ingress_thread_seconds=monotonic()-submission)
            if sample['dashboard_queued_events'] and self.native_reference_wake is not None:
                self.native_reference_wake(sample['dashboard_changed_events'])
        if revoked.is_set():
            # The durable SGO commit already won the serialized authority
            # check. Report receipt acceptance while skipping reducer adoption.
            if sample is not None and sample.get('sql_committed_at'):
                return dict(current_rows_changed=prepared[2], acknowledgment=self.acknowledgment,
                            receipt_audit=sample['receipt_audit'], sql_committed_at=sample['sql_committed_at'],
                            reference_confirmation=sample['reference_confirmation'])
            raise asyncio.CancelledError()
        adoption_started = monotonic() if sample is not None else None
        result = self.finish(prepared, states)
        if monitor_receipt and self.sgo_calculation_wake is not None:
            self.sgo_calculation_wake()
        if sample is not None:
            sample.update(reducer_adoption_seconds=monotonic()-adoption_started, ingress_completed_at=utc())
            result.update(receipt_audit=sample['receipt_audit'], sql_committed_at=sample['sql_committed_at'],
                          reference_confirmation=sample['reference_confirmation'])
        return result

    def finish(self,prepared,states):
        from app.dashboard.current_contract import snapshot_inputs
        candidate,now,changed=prepared
        self.reducer=candidate
        raw=snapshot_inputs(self.store._state);raw.update(source_status=deepcopy(states),clock_at=now,projected_at=now,state_revision=raw['state_revision']+1)
        if getattr(self.store,'_source_stopping',False):self.store.admit_shutdown_health(states)
        else:self.store.commit(raw)
        admitted=candidate.__dict__.pop('_material_admission',None)
        if admitted:
            source=admitted.pop('source')
            totals=self.metrics.setdefault('native_material_admissions',{}).setdefault(source,{})
            for name,n in dict(admitted,batches=1).items():totals[name]=totals.get(name,0)+n
        self.error=None;self.error_details=None
        self.sequence+=1;self.metrics['admitted_observations']+=1
        return dict(service_sequence=self.sequence,current_rows_changed=changed,acknowledgment=self.acknowledgment)

    def runtime_authority(self, db, row, revoked):
        from .runtime_status import AUTHORITY_LOCK

        db.execute('SELECT pg_advisory_xact_lock_shared(%s)', (AUTHORITY_LOCK,))
        owner = db.execute('SELECT runtime_id,global_stopped,paused_sources FROM data_runtime WHERE singleton').fetchone()
        if row['type'] not in ('source_health', 'sgo_status') and (revoked.is_set() or owner and (
                str(owner['runtime_id']) != self.store.provider.runtime_id or owner['global_stopped']
                or row['source'] in owner['paused_sources'] or row['type'] == 'novig_native_records'
                and 'the_odds_api' in owner['paused_sources'])):
            raise asyncio.CancelledError()
        return owner

    def accept_receipt_only(self, row, revoked):
        from app.storage.acquisition_snapshot import accept_working_receipt
        from app.storage.sgo_receipt_audit import record_working

        receipt = row['receipt_index']
        with connect() as db:
            with db.transaction():
                if revoked is not None:
                    self.runtime_authority(db, row, revoked)
                accept_working_receipt(db, receipt, checkpoint=row['checkpoint_receipt'],
                                       retrieval=row['receipt_retrieval'])
                if revoked is not None and revoked.is_set():
                    raise asyncio.CancelledError()
            # Audit evidence remains repairable from the immutable membership
            # after the paid receipt and cursor have durably committed.
            sql_committed_at = utc()
            audit = record_working(db, receipt, retrieval=row['receipt_retrieval'])
        return dict(receipt_audit=audit, sql_committed_at=sql_committed_at, acknowledgment=self.acknowledgment)

    def prepare(self,row,states,revoked=None,*,precomputed=None,yield_current_rows=False):
        return self._prepare(row,states,revoked,precomputed=precomputed,yield_current_rows=yield_current_rows)

    def _prepare(self,row,states,revoked=None,*,precomputed=None,yield_current_rows=False,inputs_only=False):
        from app.storage.current_rows import CurrentRowStore, LOCK
        from app.dashboard.current_contract import packed_size
        now=utc()
        from time import monotonic
        started=monotonic();last=started;active='validation_and_reduction';timings={}
        outside_gate = 0.0
        if isinstance(precomputed, _SgoPreparation) and precomputed.preflight:
            # Include the first pass once in the same receipt's timing.
            started, timings = precomputed.preflight
            outside_gate = last - started
            precomputed.preflight = None
        def phase(name):
            nonlocal last,active
            tick=monotonic();timings[active]=timings.get(active,0)+tick-last
            last=tick;active=name
            self.metrics['preparation']=dict(source=row.get('source'),type=row['type'],
                phase=name,phase_started=tick,seconds=tick-started,timings=dict(timings))
            return tick
        phase(active)
        try:
            if row['type'] not in ('current_aggregate_records','coverage_inventory','prediction_book','prediction_books','source_health','native_market_invalid','novig_native_records','sgo_status','oddslink_prophetx_records'):
                raise ValueError('current_ingress_type_unsupported: use admitted current records or native observations')
            if 'body' in row or 'batches' in row:
                raise ValueError('current_ingress_raw_payload_unsupported: use admitted current records')
            replay = precomputed if isinstance(precomputed, _SgoPreparation) else None
            observation_bytes = None
            if row['type']!='coverage_inventory':
                observation_bytes = replay.measure(row) if replay else packed_size(row)
                if observation_bytes>self.config['ingress_bytes']:raise ValueError('Current ingress observation capacity')
            # Aggregate pages write SQL directly. Only a native book, catalog,
            # invalidation or health transition changes the session projection.
            if row['type'] in ('current_aggregate_records','novig_native_records','sgo_status','oddslink_prophetx_records'):
                candidate=self.reducer
            else:
                # Immutable catalog/unchanged images are shared until adoption.
                # These reducers replace map entries rather than mutating them.
                from copy import copy
                candidate=copy(self.reducer)
                candidate.books=self.reducer.books.copy()
                for name in ('metadata','health','sizes','book_evidence'):
                    setattr(candidate,name,dict(getattr(self.reducer,name)))
                candidate.invalid=set(self.reducer.invalid)
            records=[];scopes=[];withdraw=set();storage_prepared=False
            sgo_links=None
            deferred_keys=set();catalog_turnover={}
            if row['type']=='oddslink_prophetx_records':
                from .oddslink_prophetx import MAX_OFFERS, SOURCE
                capture = row['capture']
                if (row['source'] != SOURCE or capture['sport_key'].upper() != row['sport']
                        or not isinstance(capture['fixtures'], list) or len(capture['fixtures']) > MAX_OFFERS//6):
                    raise ValueError('oddslink_prophetx_scope_invalid')
            elif row['type']=='sgo_status':
                if row.get('source')!='sportsgameodds' or row.get('state') not in ('connecting','available','budget_delayed','unavailable','stopped'):
                    raise ValueError('sgo_source_status_invalid')
            elif row['type']=='novig_native_records':
                from .novig_v3_current import MAX_MARKETS, identity
                records=row['records']
                if row['source']!='novig' or len(records)>2*MAX_MARKETS or len(row['withdrawn'])>MAX_MARKETS:
                    raise ValueError('novig_current_ingress_bound')
                for record in records:
                    q=record['quote']; source=q['source']
                    if (q['venue']!='novig' or source['provider']!='novig'
                            or q['novig_runtime_id']!=row['session_id'] or not q['novig_v3_evidence']):
                        raise ValueError('novig_current_ingress_identity')
                withdraw={('novig',identity(eid),identity(mid)) for eid,mid in row['withdrawn']}
            elif row['type']=='native_market_invalid':
                markets=row.get('markets') or [(row['event_id'],row['market_id'])]
                if len(markets)>128:raise ValueError('native_invalidation_batch_capacity')
                for event_id,market_id in markets:
                    key=(row['source'],event_id,market_id)
                    candidate.books.pop(key,None);candidate.metadata.pop(key,None);candidate.invalid.add(key)
                    withdraw.add(key)
            elif row['type']=='current_aggregate_records':
                if row.get('source')=='sportsgameodds' or 'sgo_reference_rows' in row:
                    sgo_links=validate_sgo_page(row)
                records=row['records']
                scopes=[dict(venue=v,competition=row['sport'],received_at=row['received_at'],aggregate_route='featured') for v in row['complete_venues']]
            else:
                observations=row['observations'] if row['type']=='prediction_books' else [row]
                retained_books=set()
                catalog_refresh=None
                if row['type']=='coverage_inventory':
                    from .current_catalog_delta import changes
                    delta=row.get('catalog_delta')
                    if delta is None:delta=changes(self.reducer.inventory,row['inventory'])
                    retained_books=delta['retained'] & set(candidate.books)
                    withdraw.update(delta['withdraw'])
                    catalog_refresh=delta['refresh'] & retained_books
                    self.metrics['catalog_delta']=dict(retained=len(retained_books),withdrawn=len(withdraw),recalculated=len(catalog_refresh))
                    if row.get('defer_catalog_refresh'):
                        # Revoke old derived rows atomically with new metadata,
                        # then let the ordinary fair book queue recalculate them.
                        # Original packed images remain owned by the reducer.
                        deferred_keys=catalog_refresh
                        withdraw.update(catalog_refresh)
                        self.metrics['catalog_delta'].update(recalculated=0,deferred=len(catalog_refresh))
                        catalog_refresh=set()
                market_lookup,_=self.catalog_indexes(candidate.inventory)
                for index,observation in enumerate(observations):
                    if observation['type']=='prediction_book':
                        book=observation['book'];ref=book['raw']['ref']
                        market=market_lookup.get((row['source'],ref['event_id'],ref['market_id']))
                        def reject(code):raise NativeAdmissionError(code,native_identity(book,row['source'],candidate,index,len(observations)))
                        if market is None:reject('native_market_not_in_catalog')
                        if ref['venue']!=row['source']:reject('native_book_source_mismatch')
                        if book['sync']!='synchronized':reject('native_book_not_synchronized')
                        if book['state']=='unknown':reject('native_book_state_unknown')
                        if book['quantity_unit']!='contracts':reject('native_book_quantity_unit_invalid')
                        if {o['outcome_id'] for o in book['outcomes']}!={side['id'] for side in market['sides']}:reject('native_book_outcomes_incomplete')
                        if book.get('book_confirmation'):
                            from .current_confirmation import validate
                            validate(book['book_confirmation'],ref,book)
                        from app.dashboard.current_contract import bounded_decimal,stamp
                        stamp(book['raw']['received_at']);stamp(book['raw'].get('exchange_at'),True)
                        for outcome in book['outcomes']:
                            for side in ('asks','bids'):
                                ladder=outcome[side]
                                if ladder is None:continue
                                if len(ladder['levels'])>4096:raise ValueError('Current book level bound')
                                for level in ladder['levels']:
                                    if not 0<=bounded_decimal(level['price']['value'])<=1 or bounded_decimal(level['quantity']['value'])<=0 or level['quantity']['unit']!='contracts':raise ValueError('Invalid current native level')
                    candidate.reduce_observation(observation)
                    if observation['type']=='prediction_book' and book['state']=='active':
                        # Current ingress already checked the complete synchronized
                        # image; SQL below still checks this owner's Stop/revocation.
                        # A legacy session-health row is not required to resume it.
                        candidate.invalid.discard((row['source'],ref['event_id'],ref['market_id']))
                # Legacy session membership also binds derived season/stage and
                # canonical matching. A counterpart catalog changing those facts
                # cannot invalidate an unchanged physical source image. Reuse its
                # exact original clocks under the newly checked metadata; never
                # carry an image across changed native terms/sides/schedule.
                candidate.books.retain_from(self.reducer.books,retained_books)
                for key in withdraw-retained_books:candidate.books.pop(key,None);candidate.metadata.pop(key,None);candidate.invalid.discard(key)
                if row['type']!='source_health':
                    for source,inventory in candidate.inventory.items():
                        if catalog_refresh is not None:
                            selected={(key[1],key[2]) for key in catalog_refresh if key[0]==source}
                            if not selected:continue
                        else:
                            if source!=row['source']:continue
                            selected={tuple(o['book']['raw']['ref'][k] for k in ('event_id','market_id')) for o in observations if o['type']=='prediction_book'}
                        market_index,event_index=self.catalog_indexes(candidate.inventory)
                        if selected:
                            events={eid for eid,_ in selected}
                            relevant=dict(inventory,
                                events=[event_index[(source,eid)] for eid in sorted(events) if (source,eid) in event_index],
                                markets=[market_index[(source,eid,mid)] for eid,mid in sorted(selected) if (source,eid,mid) in market_index])
                        else:relevant=inventory
                        catalog=dict(id='transient-current-catalog',record=dict(source=source,value=dict(inventory=relevant)))
                        books=[]
                        # reduce_observation already transferred these exact books
                        # into the candidate. The last image per key is the same
                        # one a retained-map decode would return.
                        incoming={(source,o['book']['raw']['ref']['event_id'],o['book']['raw']['ref']['market_id']):o for o in observations if o['type']=='prediction_book'}
                        book_keys=((source,eid,mid) for eid,mid in selected) if selected else candidate.books
                        for key in book_keys:
                            if key not in candidate.books or key[0]!=source:continue
                            observation=incoming.get(key) or candidate.books[key]
                            event=event_index.get(key[:2])
                            if event:
                                scopes.append(dict(venue=source,competition=event['competition'],native_event_id=key[1],native_market_id=key[2],
                                    received_at=observation['book']['raw']['received_at'],source_at=observation['book']['raw'].get('exchange_at')))
                        phase('normalization')
                        if (precomputed is not None and row['type']=='prediction_books'
                                and precomputed['source']==source and precomputed['generation']==self.reducer.generation
                                and utc_between(precomputed['prepared_at'],now,precomputed['next_phase_at'])):
                            native,errors=precomputed['records'],precomputed['errors'];storage_prepared=True
                            self.metrics['precomputed_admissions']=self.metrics.get('precomputed_admissions',0)+1
                        else:
                            if precomputed is not None:
                                self.metrics['precomputed_generation_retries']=self.metrics.get('precomputed_generation_retries',0)+1
                            executor=self.normalization_executor() if self.process_normalization else None
                            storage_prepared=executor is not None
                            native,errors=normalize_current(catalog,books,at=now,revoked=revoked,executor=executor,
                                current_images=candidate.books,prepare_records=storage_prepared)
                        records.extend(native);self.exclusions=errors[:200]
            raw_batch=None
            if row['type']=='current_aggregate_records' and 'raw_payload' in row:
                from app.comparison.offered_scope import aggregate_inventory
                raw_batch=dict(events=row['raw_payload'],dispositions=[dict(venue=v,family=f,**aggregate_inventory(row['raw_payload'],v,f,records))
                    for v in ('novig','prophetx','pinnacle') for f in ('moneyline','spread','total')])
            if sgo_links is not None:
                from app.storage.sportsgameodds_reference import prepare_routes, validate_rows

                from app.storage.current_rows import prepare as prepare_current

                # Reuse only immutable input work after losing a writer lock.
                # Page membership, lifecycle and all SQL guards run afresh.
                if replay and replay.prepared is not None:
                    phase('sgo_preparation_reused')
                    reference_body, prepared_sgo, archive_inputs, routes = replay.prepared
                else:
                    phase('sgo_reference_validation')
                    reference_body = validate_rows(row['sgo_reference_rows'])
                    phase('sgo_current_preparation')
                    prepared_sgo = prepare_sgo_current(records)
                    from app.storage.odds_archive import prepare_sgo

                    phase('sgo_archive_preparation')
                    archive_inputs = prepare_sgo(row['sgo_reference_rows'], prepared_sgo.values(), sgo_links)
                    routes = prepare_routes(row['sgo_reference_rows'])
                    if replay:
                        replay.prepared = reference_body, prepared_sgo, archive_inputs, routes
            if inputs_only:
                if not replay or replay.prepared is None:
                    raise ValueError('sgo_reference_scope_invalid')
                phase('sgo_inputs_ready')
                replay.preflight = started, timings
                return
            phase('sql_connection')
            with connect() as db:
                require_disk_space(Path(__file__).resolve().parents[2]/'.local/postgres')
                if sgo_links is None and sql_usage(db)>=SQL_BYTE_CAP:raise ValueError('current_database_storage_cap')
                rows=CurrentRowStore(db)
                cohort_key = None
                last_seen_changes = set() if sgo_links is not None and row.get('collection_mode', 'monitor') in ('monitor', 'live') else None
                last_seen_projection = dashboard_publication = None
                sql_started = phase('sql_transaction_open')
                sql_committed_at = sql_committed = audit_state = None
                with db.transaction():
                    if row['type'] == 'sgo_status':
                        from app.storage.native_trading import PUBLICATION_LOCK
                        db.execute('SELECT pg_advisory_xact_lock(%s)', (PUBLICATION_LOCK,))
                    if sgo_links is not None:
                        # Small indexed admission reads cost less than starting
                        # parallel workers on the shared collection host.
                        db.execute('SET LOCAL max_parallel_workers_per_gather=0')
                        db.execute('SET LOCAL jit=off')
                        from app.storage.native_trading import PUBLICATION_LOCK

                        # Native and SGO writers enter through the same lock
                        # before either can hold Current or physical admission.
                        phase('sgo_publication_lock_wait')
                        db.execute('SELECT pg_advisory_xact_lock(%s)', (PUBLICATION_LOCK,))
                    # Linearize ingress with persisted Stop/pause, independently
                    # of heartbeat writes. A waiting old command cannot revive it.
                    # Take the current-row lock before authority, as publication does.
                    phase('current_row_lock_wait')
                    if sgo_links is None or not yield_current_rows:
                        db.execute('SELECT pg_advisory_xact_lock(%s)', (LOCK,))
                    elif not db.execute('SELECT pg_try_advisory_xact_lock(%s) AS acquired',
                                        (LOCK,)).fetchone()['acquired']:
                        raise SgoCurrentRowsBusy('sgo_current_rows_busy')
                    phase('runtime_authority_check')
                    if revoked is not None:
                        phase('runtime_authority_lock_wait')
                        owner = self.runtime_authority(db, row, revoked)
                        phase('runtime_authority_check')
                    if sgo_links is not None:
                        from app.research.records import LOCK as STORAGE_ADMISSION_LOCK

                        # Retry the settled page without holding current rows
                        # while a native writer owns physical admission.
                        phase('storage_admission_lock_try')
                        if not db.execute('SELECT pg_try_advisory_xact_lock(%s) acquired',
                                          (STORAGE_ADMISSION_LOCK,)).fetchone()['acquired']:
                            raise LockNotAvailable('current_storage_admission_busy')
                    # After this point a rollback must rebuild the batch.
                    if replay:
                        replay.prepared = None
                    phase('sql_admission')
                    if sgo_links is not None:
                        if sql_usage(db)>=SQL_BYTE_CAP:raise ValueError('current_database_storage_cap')
                    if row['type']=='oddslink_prophetx_records':
                        from app.comparison.public_sportsbook_estimate import allowed
                        from app.storage.current_row_state import source_status
                        from app.storage.store import stamp
                        from .current_policy import live_enabled
                        from .oddslink_prophetx import SOURCE, keep_unchanged_schedule, live_occurrences, records as normalize_prophetx
                        from .runtime_status import read_runtime
                        owner = read_runtime(db)
                        if not allowed(owner) or 'prophetx' in owner['paused_sources']:
                            raise asyncio.CancelledError()
                        received = capture['received_at']
                        live = live_occurrences(db, row['sport'], stamp(received)) if live_enabled(self.config) else None
                        records = normalize_prophetx(capture, live=live, families=self.config['families'])
                        if records:
                            keep_unchanged_schedule(db, records)
                            source_status(db.execute, SOURCE, dict(state='available', reason_code='oddslink_board_admitted',
                                          reason='Timestamped ProphetX prices from OddsLink.'), now)
                            scopes = [dict(venue='prophetx', competition=row['sport'], native_event_id=eid,
                                           received_at=received, source_at=capture['generated_at'],
                                           aggregate_route='oddslink_event')
                                      for eid in sorted({record['event']['id'] for record in records})]
                    if raw_batch is not None:
                        from app.storage.aggregate_receipts import save
                        save(db,kind='featured',sport=row['sport'],received_at=row['received_at'],
                             receipt_sha256=row.get('receipt_sha256'),payload=raw_batch)
                    if sgo_links is not None:
                        from app.storage.current_rows import contract_id
                        from app.storage.native_trading_sgo_publication import line_changes as dashboard_lines, queue_page
                        from app.storage.sportsgameodds_reference import (
                            apply_event_lifecycle, current_offer_quote_links, notify_dashboard_reference_change,
                            upsert_frames, upsert_validated_rows, withdraw_current_offers,
                        )
                        quote_changes, event_changes = [], []
                        receipt = row.get('receipt_index')
                        quote_outcomes = {} if receipt is not None else None
                        accepted_frames = set() if receipt is not None else None
                        phase('sgo_reference')
                        reference_timings, page_usage = {}, {}
                        upsert_validated_rows(db, row['sgo_reference_rows'], reference_body,
                                              dashboard_changes=quote_changes, last_seen_changes=last_seen_changes,
                                              audit=quote_outcomes, timings=reference_timings, archive_inputs=archive_inputs,
                                              routes=routes, page_usage=page_usage)
                        phase('sgo_offer_links')
                        sgo_links = current_offer_quote_links(db, sgo_links)
                        records = [record for record in records if contract_id(record) in sgo_links]
                        phase('sgo_frames')
                        upsert_frames(db, row['sgo_event_frames'], accepted=accepted_frames, page_usage=page_usage)
                        phase('sgo_event_lifecycle')
                        lifecycle_changes, records = apply_event_lifecycle(
                            db, row['sgo_event_frames'], row['sgo_reference_rows'], records,
                            dashboard_changes=event_changes)
                        phase('sgo_current_rows')
                    if row['type']=='sgo_status' or sgo_links is not None:
                        from app.storage.current_row_state import source_status
                        status = (dict(state=row['state'],reason_code=row['reason_code'],reason=row['reason'])
                                  if row['type']=='sgo_status' else dict(state='available',reason_code='sgo_page_received',reason=SGO_PAGE_ADMITTED))
                        if status['reason_code'] == 'sgo_connecting':
                            # Only a clean restart can resume an admitted source.
                            # A pause, outage or incomplete startup needs a new page.
                            prior = db.execute("""SELECT state FROM public.current_row_state
                                WHERE kind='source' AND identity='sportsgameodds' FOR UPDATE""").fetchone()
                            if (prior and prior['state'].get('state') == 'available'
                                    and prior['state'].get('reason_code') in ('sgo_page_received', 'sgo_schedule_resumed')):
                                status['can_resume'] = True
                        status_changed = source_status(db.execute, 'sportsgameodds', status, now)
                        if status_changed:
                            from app.storage.sportsgameodds_reference import notify_dashboard_reference_change
                            from app.storage.store import hashed
                            from .current_policy import aggregate_scope

                            notify_dashboard_reference_change(db, aggregate_scope(self.config), hashed([status, now]))
                    admit=rows._upsert_prepared if storage_prepared else rows.upsert_records
                    from app.storage.native_admission_metrics import MaterialRows
                    material_rows=MaterialRows() if row['type'] in ('prediction_books','prediction_book') else None
                    admitted_records = records
                    if sgo_links is not None:
                        admit = rows._upsert_prepared
                        current_timings = {}
                        admitted_records = [prepared_sgo.get(id(record)) or prepare_current(record)
                                            for record in records]
                    changed=admit(admitted_records,scopes=scopes,authoritative=bool(scopes),source_status=states,now=now,
                                  **({'material_rows':material_rows} if material_rows is not None else {}),
                                  **({'quote_links':sgo_links, 'timings':current_timings} if sgo_links is not None else {}))
                    if sgo_links is not None:
                        phase('sgo_lifecycle_and_line_presence')
                        changed += lifecycle_changes + withdraw_current_offers(db, row['sgo_reference_rows'], sgo_links)
                        from app.storage.sgo_line_presence import observe
                        replacement_ids = set()
                        line_changes = observe(db, row['sgo_reference_rows'], include_alternates=row.get('sgo_include_alt_lines') is True,
                                               events=row['event_scopes'], received_at=row['received_at'], dashboard_quote_ids=replacement_ids)
                        changed += line_changes
                        dashboard_changes = [item for item, _facts in quote_changes]
                        dashboard_changes.extend(event_changes)
                        dashboard_changes.extend(dashboard_lines(db, replacement_ids))
                    if row['type'] == 'sgo_status' and status_changed:
                        from app.storage.market_delivery import reference_status
                        reference_status(db, utc())
                    phase('native_depth')
                    if row['type'] in ('prediction_book','prediction_books'):rows.replace_native_books([o['book'] for o in observations])
                    if row['type']=='coverage_inventory':
                        # A catalog identity change invalidates an already-held book;
                        # absence on a partial discovery page alone is not removal.
                        memberships=candidate.memberships();prior_memberships=self.reducer.memberships()
                        for key,prior in prior_memberships.items():
                            if key not in memberships or memberships[key]==prior or key in retained_books:continue
                            withdraw.add(key)
                    reimaging=delta.get('reimaging',set()) if row['type']=='coverage_inventory' else set()
                    if row['type']=='coverage_inventory':
                        # Prior inactive bodies get one catalog interval. A
                        # restart, partial readmission or retirement cannot
                        # accumulate historical bodies behind the active view.
                        db.execute('DELETE FROM current_contract_storage WHERE NOT active')
                        for reason,keys in (('derived_refresh',deferred_keys),('reimage',reimaging),
                                            ('retirement_or_native_change',withdraw-reimaging-deferred_keys)):
                            if keys:catalog_turnover[reason]=rows.withdraw_native_markets(keys,reimaging=reason=='reimage',deferred=reason=='derived_refresh',measure=True)
                    else:rows.withdraw_native_markets(withdraw,reimaging=row.get('reimaging') is True)
                    if revoked is not None and revoked.is_set():raise asyncio.CancelledError()
                    if sgo_links is not None:
                        from app.storage.delivery_clocks import sgo_admitted
                        sgo_admitted(db, set(row['event_scopes'].values()), row['received_at'])
                        phase('sgo_dashboard_publication')
                        dashboard_publication = queue_page(
                            db, dashboard_changes, received_at=row['received_at'], receipt_sha256=row['receipt_sha256'],
                            paused=owner['paused_sources'] if revoked is not None and owner else (), at=utc(),
                            receipt_id=f"sgo:{receipt['attempt_id']}" if receipt is not None else None,
                        )
                        if dashboard_changes:
                            # Includes cheap unchanged confirmations, for
                            # which there is no new native snapshot to notify.
                            notify_dashboard_reference_change(db, set(row['event_scopes'].values()), row['receipt_sha256'])
                        if row.get('collection_run'):
                            from app.storage.pregame_cohorts import enqueue
                            cohort_key = enqueue(db, row['collection_run'], row['event_scopes'], now,
                                received_at=row['received_at'], receipt_sha256=row['receipt_sha256'], records=records,
                                references=row['sgo_reference_rows'], frames=row['sgo_event_frames'])
                    if sgo_links is not None:
                        phase('sgo_sql_archive')
                    from app.storage import odds_archive
                    if odds_archive.enabled():
                        with odds_archive.capture(db) as archive:
                            if row['type'] in ('coverage_inventory','native_market_invalid'):
                                prior_inventory = self.reducer.inventory.get(row['source'], {})
                                prior_events = {event['id']: event for event in prior_inventory.get('events', ())}
                            if row['type']=='coverage_inventory':
                                inventory = row['inventory'].get(row['source'], {})
                                events = {event['id']: event for event in inventory.get('events', ())}
                                for market in inventory.get('markets', ()):
                                    if market.get('inventory_recovery_disposition')=='suspected_absent':
                                        key = (row['source'], market['event_id'], market['id'])
                                        archive.append((key[0], odds_archive.observation_gap,
                                                        (key, now, 'discovery_suspected_absent'),
                                                        {'event': events.get(key[1])}))
                                for key in sorted(withdraw-deferred_keys-reimaging):
                                    if key[0] in odds_archive.FEEDS:
                                        archive.append((key[0], odds_archive.observation_gap,
                                                        (key, now, 'discovery_or_definition_changed'),
                                                        {'event': events.get(key[1]) or prior_events.get(key[1])}))
                            if row['type']=='native_market_invalid' or row['type']=='coverage_inventory':
                                for key in sorted(withdraw if row['type']=='native_market_invalid' else reimaging):
                                    if key[0] in odds_archive.FEEDS:
                                        archive.append((key[0], odds_archive.observation_gap,
                                                        (key, now, 'native_synchronization_lost'),
                                                        {'event': prior_events.get(key[1])}))
                            current_states = {f: state for f,state in states.items() if f in odds_archive.FEEDS}
                            if row['type']=='sgo_status' or sgo_links is not None:
                                current_states['sportsgameodds'] = status
                            for feed, state in current_states.items():
                                archive.append((feed, odds_archive.source_status, (feed,state,now), {}))
                            if sgo_links is not None:
                                archive.append(('sportsgameodds', odds_archive.sgo_page, (row,), {}))
                    if cohort_key is not None:
                        phase('cohort_stage')
                        self.stage_cohort(db, cohort_key, row['event_scopes'], now)
                    if revoked is not None and revoked.is_set():raise asyncio.CancelledError()
                    if last_seen_changes:
                        from app.diagnostics import failure
                        from app.storage.sgo_last_seen import project

                        phase('sgo_last_seen_projection')
                        try:
                            last_seen_projection = project(db, last_seen_changes, row['sgo_reference_rows'],
                                received_at=row['received_at'], digest=row['receipt_sha256'], at=utc())
                        except Exception as exc:
                            failure(__name__, 'sgo_last_seen_projection', exc)
                            last_seen_projection = dict(state='projection_failed', saved=0)
                        if revoked is not None and revoked.is_set():raise asyncio.CancelledError()
                    if sgo_links is not None:
                        phase('paper_trail_write')
                        from app.storage.paper_t10_trail import record_sportsbook

                        occurrences = [(frame['event_id'], frame['facts']['starts_at'])
                                       for frame in row['sgo_event_frames']]
                        record_sportsbook(db, occurrences, received_at=row['received_at'], at=utc())
                        if (receipt := row.get('receipt_index')) is not None:
                            from app.storage.acquisition_snapshot import accept_working_receipt
                            from app.storage.sgo_receipt_audit import page_evidence, record_working

                            phase('sgo_receipt_index')
                            summary = None
                            if not row['checkpoint_receipt'] and (row['receipt_retrieval'] or {}).get('requested_event_ids'):
                                summary = page_evidence(receipt, row['event_scopes'], row['sgo_reference_rows'], quote_outcomes)
                            accept_working_receipt(db, receipt, checkpoint=row['checkpoint_receipt'],
                                                   retrieval=row['receipt_retrieval'], evidence=summary)
                            phase('sgo_receipt_audit')
                            audit_state = record_working(db, receipt, scopes=row['event_scopes'], retrieval=row['receipt_retrieval'],
                                   reference_rows=row['sgo_reference_rows'], outcomes=quote_outcomes,
                                   frames=accepted_frames, working_links=sgo_links,
                                   lifecycle=dashboard_changes)
                        if revoked is not None and revoked.is_set():raise asyncio.CancelledError()
                        phase('commit_observation')
                if sgo_links is not None:
                    sql_committed_at = utc()
                    sql_committed = phase('sql_committed')
                    if row.get('collection_mode') == 'monitor':
                        self.sgo_monitor_admission_idle.set()
                if dashboard_publication is not None:
                    self.metrics['sgo_dashboard_publication'] = dashboard_publication
                if last_seen_projection is not None:
                    self.metrics['sgo_last_seen'] = last_seen_projection
                projection_started = phase('post_commit_projection')
                # The paid facts and generation fence are durable here.
                # Native revaluation runs in a separate transaction.
                self.project_committed(db, row, records, sgo_links, cohort_key, now, phase)
                projection_finished = phase('post_commit_finalize')
            if row['type']=='coverage_inventory':
                self.metrics['catalog_storage_turnover']=dict(at=utc(),source=row['source'],generation=row['generation'],reasons=catalog_turnover)
            if material_rows is not None:
                candidate._material_admission=dict(material_rows.counts(utc()),source=row['source'],books=len(observations),normalized=len(records))
            phase('complete')
            prepared = dict(self.metrics['preparation'], records=len(records), scopes=len(scopes), withdrawn=len(withdraw))
            self.metrics['recent_preparations'] = (self.metrics.get('recent_preparations', []) + [prepared])[-32:]
            if sgo_links is not None:
                # Native book admissions can fill the shared ring while SGO is waiting for budget.
                lock_wait = sum(timings.get(phase, 0) for phase in (
                    'sgo_publication_lock_wait', 'current_row_lock_wait', 'runtime_authority_lock_wait',
                ))
                commit_seconds = timings.get('commit_observation')
                sql_finished = sql_committed if sql_committed is not None else projection_started
                confirmation = next((dict(quote_id=change['input_id'], event_id=change['event_id'],
                                          revision=change['revision']) for change, facts in quote_changes
                                     if change['kind'] in ('changed','confirmed') and facts.get('available')), None)
                sample = dict(prepared, preparation_outside_gate_seconds=outside_gate, received_at=row['received_at'],
                              attempt_id=(receipt or {}).get('attempt_id'), pull_id=(receipt or {}).get('pull_id'),
                              receipt_sha256=row['receipt_sha256'], receipt_audit=audit_state, dashboard_offers=dashboard_publication['affected'],
                              dashboard_queued_events=dashboard_publication['queued'],
                              dashboard_changed_events=tuple(dict.fromkeys(
                                  change['event_id'] for change in dashboard_changes if change['material'])),
                              dashboard_published_offers=dashboard_publication['published'],
                              dashboard_expired_offers=dashboard_publication['expired'],
                              dashboard_unavailable_offers=dashboard_publication.get('unavailable', 0),
                              dashboard_unavailable_reason=dashboard_publication.get('reason'),
                              observation_bytes=observation_bytes, collection_mode=row.get('collection_mode'),
                              sql_committed_at=sql_committed_at,
                              reference_confirmation=confirmation, reference_seconds=reference_timings,
                              current_row_phases=current_timings,
                              sql_committed_seconds=sql_committed-started if sql_committed is not None else None,
                              sql_lock_wait_seconds=lock_wait, sql_commit_seconds=commit_seconds,
                              sql_execution_seconds=max(0, sql_finished-sql_started-lock_wait-(commit_seconds or 0)),
                              post_commit_projection_seconds=projection_finished-projection_started,
                              leagues=sorted(set(row['event_scopes'].values())),
                              reference_rows=len(row['sgo_reference_rows']), event_frames=len(row['sgo_event_frames']))
                self.metrics['recent_sgo_preparations'] = (self.metrics.get('recent_sgo_preparations', []) + [sample])[-16:]
            return candidate,now,changed
        except Exception as exc:
            from app.diagnostics import failure_details
            phase(active)
            self.error=type(exc).__name__;self.error_details=failure_details(exc);self.metrics['rejected_observations']+=1
            raise

    def stage_cohort(self, db, key, events, now):
        from app.diagnostics import failure
        from app.storage.current_pregame import process
        from app.storage.pregame_cohorts import seal
        from app.storage.store import stamp

        try:
            with db.transaction():
                # The source transaction holds the same current-row lock used
                # by calculation. Keep optional staging SQL within the existing
                # contention budget while that transaction owns Stop authority.
                setting = db.execute("SELECT current_setting('statement_timeout') value").fetchone()['value']
                budget = db.execute("SELECT current_setting('lock_timeout') value").fetchone()['value']
                if budget != '0':
                    db.execute("SELECT set_config('statement_timeout',%s,true)", (budget,))
                keys = ['sportsgameodds:'+event for event in sorted(events)]
                process(db, keys=keys, limit=len(keys), at=stamp(now))
                seal(db, key)
                db.execute("SELECT set_config('statement_timeout',%s,true)", (setting,))
        except Exception as exc:
            failure(__name__, 'current_ingress_cohort_stage', exc)

    def project_committed(self, db, row, records, sgo_links, cohort_key, now, phase):
        from app.diagnostics import failure, failure_details
        from app.storage.current_pregame import process
        from app.storage.pregame_cohorts import attempt_projection

        try:
            if (sgo_links is not None and row.get('collection_mode') == 'monitor'
                    and self.sgo_calculation_wake is not None):
                # Admission triggers already queued the newest committed game
                # revision and staged any mode-specific receipt. Let the owner
                # finish that local work after releasing the provider turn.
                phase('cohort_projection_deferred' if cohort_key is not None else 'current_calculation_deferred')
                return
            sources = [record['quote']['source'] if 'quote' in record else record.get('source')
                       for record in records]
            keys = {source['provider']+':'+source['native_event_id'] for source in sources if source}
            if sgo_links is not None:keys.update('sportsgameodds:'+event for event in row['event_scopes'])
            if keys and cohort_key is None:
                phase('current_calculation')
                recent = process(db, keys=sorted(keys), limit=len(keys))
                self.metrics['current_calculations'] = recent
                self.metrics['recent_current_calculations'] = (self.metrics.get('recent_current_calculations', []) + recent)[-32:]
            if cohort_key is not None:
                phase('cohort_projection')
                self.metrics['cohort_projection'] = attempt_projection(db, cohort_key, at=now)
        except Exception as exc:
            failure(__name__, 'current_ingress_post_commit_projection', exc)
            self.metrics['cohort_projection' if cohort_key else 'post_commit_calculation'] = dict(
                state='pending', reason='local_projection_failed', diagnostics=failure_details(exc))


class DatabasePipeline:
    """Current-row startup, expiry and Stop for the independent data owner."""
    def __init__(self,service):
        self.service=service;self.closed=False;self.task=None
        self.error=None;self.error_details=None;self.wake=asyncio.Event();self.used=None;self.maintenance=None
        self.maintenance_failures=0;self.maintenance_last_success_at=None
        self.last_compaction_check=0
        self.cohort_projection=None
    async def start(self):
        from app.storage.current_rows import CurrentRowStore
        from .current_policy import aggregate_scope, native_scope, native_markets
        try:
            with connect() as db:
                Store(db).ensure_runtime_schema();rows=CurrentRowStore(db)
                with db.transaction():
                    # Process restart reconciles committed current facts. Exact
                    # runtime/result bindings invalidate old selection authority;
                    # neither an app nor data restart resets the data epoch.
                    for venue in ('kalshi','polymarket_us','novig','prophetx','pinnacle'):
                        native=venue in ('kalshi','polymarket_us')
                        rows.expire_out_of_scope(venue,native_scope(self.service.config) if native else aggregate_scope(self.service.config),
                            native_markets(self.service.config) if native else self.service.config['families'])
                    rows.expire()
                from app.storage.pregame_cohorts import bootstrap
                bootstrap(db)
            await asyncio.to_thread(self.recover_cohorts, startup=True)
            self.error=None
            self.task=asyncio.create_task(self.run_maintenance(),name='predict-current-expiry')
        except Exception as exc:
            from app.diagnostics import failure_details
            self.error=type(exc).__name__;self.error_details=failure_details(exc)
            raise

    def recover_cohorts(self, *, startup=False):
        from app.diagnostics import failure, failure_details
        from app.storage.pregame_cohorts import recover

        try:
            with connect() as db:
                outcomes = recover(db, at=utc(), include_deferred=startup)
            if outcomes:
                self.cohort_projection = dict(completed=sum(item['state']=='complete' for item in outcomes),
                    pending=[item for item in outcomes if item['state']=='pending'])
                expired = sum(item['state']=='expired' for item in outcomes)
                if expired:self.cohort_projection['expired'] = expired
        except Exception as exc:
            failure(__name__, 'pregame_cohort_recovery', exc)
            self.cohort_projection = dict(completed=0, pending=[dict(state='pending',
                reason='cohort_projection_failed', diagnostics=failure_details(exc))])

    def tick(self):
        # Deliberately no journal, diagnostic, cursor, snapshot or publication path.
        if not self.closed:
            self.recover_cohorts()
            from app.storage.current_rows import CurrentRowStore
            with connect() as db:
                # Expiry contention must not starve independent committed
                # retention/reclamation. Preserve its error after that work.
                expiry_error=None
                try:CurrentRowStore(db).expire()
                except Exception as exc:expiry_error=exc
                from app.storage.storage_maintenance import maintain
                # Frequent in-place reuse must not multiply expensive whole-
                # database compaction scans or monopolize the publication lock.
                compact=monotonic()-self.last_compaction_check>=60 or bool((self.maintenance or {}).get('continue_compaction'))
                from .background_work import BACKGROUND
                self.maintenance=maintain(db,collecting=True,compact=compact,
                    yield_requested=BACKGROUND.critical_acquisition_pressure)
                if compact and self.maintenance.get('state')!='busy':
                    self.last_compaction_check=monotonic()
                if expiry_error is not None:raise expiry_error
                self.used=sql_usage(db)
                if self.maintenance.get('state')!='busy':
                    self.error=None;self.error_details=None;self.maintenance_failures=0
                    self.maintenance_last_success_at=utc()
        return 0
    async def run_maintenance(self):
        while not self.closed:
            try:await asyncio.wait_for(self.wake.wait(),timeout=15)
            except TimeoutError:pass
            self.wake.clear()
            if self.closed:break
            try:
                await asyncio.to_thread(self.tick)
            except Exception as exc:
                from app.diagnostics import failure_details
                self.error=type(exc).__name__;self.error_details=failure_details(exc)
                self.maintenance_failures+=1
                # No paid work or immediate retries. The next maintenance turn
                # must be able to prove recovery after a transient lock failure.
    async def close(self):
        self.closed=True;self.wake.set()
        if self.task:
            try:await asyncio.wait_for(asyncio.shield(self.task),timeout=self.service.config['cleanup_seconds'])
            except TimeoutError:return False
        return True
    def status(self):
        error=getattr(self.service.sink,'error',None) or self.error
        ingress=getattr(self.service.sink,'error',None)
        used=self.used
        return dict(database='prediction_arb',socket='.local/pgsocket',schema='012_current_rows.sql',
            state='unavailable' if error else 'available',error='database_unavailable' if error else None,
            failure_owner='ingress' if ingress else 'maintenance' if self.error else None,
            ingress_failure=getattr(self.service.sink,'error_details',None) if ingress else None,
            maintenance_failure=self.error_details,maintenance_failures=self.maintenance_failures,
            cohort_projection=self.cohort_projection,
            maintenance_last_success_at=self.maintenance_last_success_at,
            maintenance=self.maintenance,backlog_bytes=0,imported_records=0,
            pending_calculations=0,busy=False,sql_byte_cap=SQL_BYTE_CAP,sql_bytes=used,
            observation_representation='current event/contract/offer/shared depth upserts; transient calculations',
            journal_byte_cap=0,journal_segment_byte_cap=0,finite_failure_limit=0)
