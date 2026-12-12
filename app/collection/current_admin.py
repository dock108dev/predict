"""Read-only operator projection and locally generated, bounded issue vocabulary."""
from copy import deepcopy
import re
import time
from app.dashboard.current_contract import packed, stamp
from .current_policy import SPORTS, aggregate_provider, RETIRED_ODDS_SOURCE
from .current_sink import utc

VENUES = ('kalshi','polymarket_us','novig','prophetx')
SITES = {'novig':'https://novig.com','prophetx':'https://prophetx.co','kalshi':'https://docs.kalshi.com','polymarket_us':'https://docs.polymarket.us','the_odds_api':'https://the-odds-api.com','sportsgameodds':'https://sportsgameodds.com','service':'local','paper':'local'}
# Only developer-owned codes enter persistence. Unknown exception/provider text
# is suppressed even when it consists entirely of letters and numbers.
CODES = {'native_http_framing_error','native_http_length_mismatch','native_http_timeout','native_http_transport_error','http_429','http_500','http_502','http_503','http_504'} | {'issue_retention_invalid','native_identity_exclusion'} | set('''sanitized_failure ValueError OSError RuntimeError TimeoutError ConnectionError ClientError InvalidStatus KeyError TypeError BudgetStop rss_cap ownership_or_authority_unavailable worker_cleanup_timeout source_cleanup_unresolved cleanup_safety_unresolved attended_runtime_deadline retry_after_outside_operational_envelope current_discovery_retained_cap provider_backoff_pending native_source_inventory_cap current_connection_cap websocket_retry_after_outside_envelope dedicated_credential_missing_or_invalid aggregate_offering_unobserved aggregate_credentials_unavailable aggregate_transport_closed aggregate_response_byte_cap aggregate_encoding_unsupported aggregate_secret_echo_suppressed aggregate_dispatch_revoked aggregate_idle clock_jump aggregate_runtime_envelope_consumed aggregate_transport_uncertain aggregate_rate_limit aggregate_authentication aggregate_http_failure aggregate_bootstrap_schema reset_window_unknown aggregate_common_sport_unobserved aggregate_admission_failed bootstrap_budget_delayed aggregate_budget_delayed reset_window_evidence_invalid reset_window_evidence_unverified quota_missing_duplicate_or_malformed quota_ceiling_or_headers_contradictory quota_ledger_missing quota_ledger_corrupt_or_oversize quota_record_capacity clock_continuity_unknown clock_regression quota_persistence_failed quota_ledger_unavailable reset_window_not_current reset_transition_unresolved acquisition_ownership_required invalid_reservation qualification_envelope_invalid qualification_envelope_expired qualification_envelope_consumed qualification_scope_invalid reset_window_expired quota_unknown ambiguous_dispatch_unresolved quota_reserve_or_exhausted dispatch_not_reserved response_without_dispatch quota_counter_or_charge_contradictory bootstrap_unexpected_charge'''.split())
CATEGORIES = set('authentication entitlement offering_unobserved malformed_source connection local_defect cleanup resource discovery ownership rate_limit quota_or_source identity_exclusion'.split())
CODES.update('restart_identity_unknown restart_clock_evidence_contradictory restart_not_established restart_accounting_refresh_required reservation_owner_conflict'.split())
CODES.update('native_discovery_wire_byte_cap native_discovery_decoded_byte_cap prediction_session_byte_cap prediction_discovery_request_cap current_snapshot_request_cap native_http_timeout native_http_transport_error current_observation_record_cap current_observation_storage_cap current_observation_incomplete_tail'.split())
CODES.update('recovery_active_transport recovery_context_mismatch recovery_credential_changed recovery_evidence_invalid recovery_evidence_expired recovery_coverage_mismatch recovery_completion_invalid recovery_identity_invalid recovery_already_activated recovery_observation_failed recovery_observation_consumed late_receipt_identity_required response_identity_invalid'.split())
CODES.update('current_observation_manifest_corrupt current_observation_integrity_failed current_observation_disk_free_floor current_observation_segment_cap current_database_storage_cap'.split())
CODES.update('source_commit_failed source_worker_exited source_status_commit_failed dashboard_worker_retrying dashboard_worker_failed sgo_account_or_collection_unavailable paper_worker_exited decision_commit_failed grade_commit_failed duplicate_decisions dashboard_read_window_missed dashboard_offer_evidence_unavailable paper_database_unavailable database_permission_denied storage_io_error capture_priority_read_failed worker_exited research_record_capacity research_retention_capacity research_disposition_capacity research_sql_runway'.split())
CODES.add('vacuum_requires_migration_role')

def code(value):
    value=str(value)
    return value if value in CODES or re.fullmatch(r'(http|websocket)_[1-5][0-9]{2}',value) else 'sanitized_failure'


def advice(category, failure):
    if failure == 'vacuum_requires_migration_role':
        return ('storage_maintenance', 'Physical database usage is near a write limit.',
                'Run the guarded physical maintenance command with the migration login.')
    if category in ('authentication','entitlement') or failure in ('aggregate_authentication','aggregate_credentials_unavailable'):
        return 'authentication_entitlement', 'Affected feed cannot acquire prices.', 'Check the dedicated credential and provider entitlement, then recover with a fresh runtime.'
    if category=='offering_unobserved':
        return 'query_offering_gap', 'No offering observed in this exact query; other sources remain useful.', 'Wait for the normally due affordable slot; investigate this offering without repeated coverage searches.'
    if category=='identity_exclusion':
        return 'identity_predicate', 'Identity or predicate is unverified; affected comparisons are withheld.', 'Inspect the exact exclusion and binding evidence; preserve source-local prices.'
    if category=='cleanup':
        return 'local_cleanup', 'Ownership remains held; recovery is blocked.', 'Resolve client/task cleanup before reopening; preserve reservations.'
    if category=='quota_or_source' and any(x in failure for x in ('quota','clock','reset','budget','ambiguous','reservation')):
        return 'budget_accounting', 'Metered acquisition waits for safe accounting or its scheduled slot.', 'Inspect dated usage, unresolved charges, reset evidence and next due; preserve spend.'
    if category in ('connection','rate_limit') or failure in ('aggregate_transport_uncertain','aggregate_http_failure','aggregate_rate_limit'):
        return 'transport_uncertainty', 'Affected source transport is unavailable; freshness is separate.', 'Respect backoff; inspect cleanup and any uncertain charge before recovery.'
    if category=='malformed_source' or failure=='aggregate_bootstrap_schema':
        return 'malformed_source', 'Rejected data cannot replace valid admitted inputs.', 'Inspect the bounded admission reason; repair or wait for a complete valid image.'
    return 'local_admission_resource', 'Affected source is unavailable or unqualified; independent paths continue.', 'Inspect exclusions and resource limits; fix the smallest local defect before recovery.'


def issue(service, venue, category, failure):
    from .current_policy import aggregate_scope, native_scope, native_markets
    venue=venue if venue in (*VENUES,'the_odds_api','sportsgameodds','service','paper') else 'service'
    category=category if category in CATEGORIES else 'local_defect'
    failure=code(failure)
    provider=venue
    affected=[venue] if venue in VENUES else ['novig','prophetx'] if venue in ('the_odds_api','sportsgameodds') else [] if venue=='paper' else list(VENUES)
    kind,impact,action=advice(category,failure)
    worker=service.workers.get(provider)
    q=worker.ledger.snapshot() if worker and hasattr(getattr(worker,'ledger',None),'snapshot') else None
    context=getattr(worker,'issue_context',{})
    at=utc()
    return dict(schema='predict-site-issue-2',provider=provider,site=SITES[provider],affected_venues=affected,
        endpoint_class=context.get('endpoint_class', 'discovery_or_book' if venue in ('kalshi','polymarket_us') else 'service_or_quota'),
        runtime_id=service.runtime_id,attempt_id=context.get('attempt_id',service.runtime_id),candidate_digest=service.digest,
        first_at=at,last_at=at,occurrences=1,category=category,kind=kind,code=failure,
        scope=dict(sports=[context['sport']] if context.get('sport') else aggregate_scope(service.config) if provider in ('the_odds_api','sportsgameodds') else native_scope(service.config),
            families=service.config['families'] if provider in ('the_odds_api','sportsgameodds') else native_markets(service.config)),
        impact=impact,healthy_independent_paths=[v for v in VENUES if v not in affected and service.states[v]['state']=='available'],
        credits=0 if provider in ('kalshi','polymarket_us') else context.get('charged_credits'),
        reserved_credits=0 if provider in ('kalshi','polymarket_us') else None if q is None else q.get('reserved'),retry_count=getattr(worker,'metrics',{}).get('retries',0),
        backoff_seconds=service.config['backoff_seconds'] if venue in ('kalshi','polymarket_us') else [],next_action=action)


def age(at):
    if at is None:return None
    try:
        value=(stamp(utc())-stamp(at)).total_seconds()
        return value if value>=0 else None
    except (ValueError,TypeError):return None


def valid_receipt(metrics, receipt_times=(), observed_receipts=()):
    """Validated provider receipt is independent of the diagnostic quote cache.

    Failed HTTP responses and account-usage observations are deliberately absent.
    SQL-mode SGO can receive valid pages without retaining any diagnostic quotes.
    """
    from app.storage.store import stamp as receipt_clock

    candidates = []
    for value, owner in [(metrics.get('last_valid_received_at'), 'validated_provider_page'),
                         *((value, 'retained_price') for value in receipt_times),
                         *((value, 'source_state') for value in observed_receipts)]:
        if value:
            try:
                candidates.append((receipt_clock(value), owner))
            except (ValueError, TypeError):
                continue
    if not candidates:
        return dict(at=None, basis=None)
    at, basis = max(candidates, key=lambda item: item[0])
    return dict(at=at.isoformat(), basis=basis)


def project(service, raw, *, accounting=None):
    store=service.store
    # This projection is synchronous and read-only. Keep the defensive-copy
    # snapshot API for callers that retain or edit state, not status summaries.
    if store:store.refresh_age()
    state=store._state if store else None
    index=store.index(state) if state else {}
    from app.comparison.coverage import current_rows
    if hasattr(service,'coverage'):
        exclusions=[dict(sport=e.get('sport'),venue=e.get('source'),reason=e.get('reason_code')) for e in getattr(service.sink,'exclusions',[])]
        raw['coverage']=service.coverage.snapshot(current_rows(index),exclusions=exclusions)
        # Compact inventory types survive the cross-process runtime status even
        # when an encountered native contract cannot be admitted as a price.
        encountered=set()
        for source,catalog in getattr(getattr(service.sink,'reducer',None),'inventory',{}).items():
            events={e['id']:e for e in catalog.get('events',[])}
            for market in catalog.get('markets',[]):
                event=events.get(market.get('event_id'),{})
                sport=event.get('competition',event.get('sport'))
                family=market.get('market_type') or market.get('family') or 'unknown'
                period=market.get('period') or 'unknown'
                if sport in SPORTS and source in service.coverage.configured:
                    encountered.add((sport,source,str(family)[:100],str(period)[:100]))
        raw['coverage']['encountered_types']=[dict(league=s,source=v,family=f,period=p) for s,v,f,p in sorted(encountered)[:256]]
    panels=[]
    provider = aggregate_provider(service.config)
    if service.config.get('aggregate_provider') == RETIRED_ODDS_SOURCE:
        provider = RETIRED_ODDS_SOURCE
    active_sources = [('kalshi', ['kalshi']), ('polymarket_us', ['polymarket_us'])]
    if provider != 'disabled':
        active_sources.append((provider, ['novig', 'prophetx']))
    for provider, venues in active_sources:
        worker=service.workers.get(provider)
        metrics=(raw.get('metrics') or {}).get(provider, {})
        quotes=[x['quote'] for x in index.values() if x['quote']['venue'] in venues]
        source_times=[q['times']['source_at'] for q in quotes if q['times'].get('source_at')]
        receipt_times=[q['times']['received_at'] for q in quotes if q['times'].get('received_at')]
        # The latest source observation is not the age of every retained quote.
        latest=max(source_times,key=stamp) if source_times else None
        received=max(receipt_times,key=stamp) if receipt_times else None
        observed_sources=[service.states[v].get('source_at') for v in venues if service.states[v].get('source_at')]
        observed_receipts=[service.states[v].get('received_at') for v in venues if service.states[v].get('received_at')]
        receipt = valid_receipt(metrics, receipt_times, observed_receipts)
        summaries={v:deepcopy(service.states[v]) for v in venues}
        backoff=max(0,getattr(worker,'backoff_until',0)-time.monotonic())
        latest_issue=next((i for i in reversed(service.issues) if i['runtime_id']==service.runtime_id and any(v in i['affected_venues'] for v in venues)),None)
        done=service.tasks[provider].done() if provider in service.tasks else None
        state_values={v['state'] for v in summaries.values()}
        behavior=('retired' if provider=='the_odds_api'
            else 'owner_stop' if provider in getattr(service,'paused_sources',()) or getattr(service,'globally_stopped',False)
            else 'unavailable' if provider=='sportsgameodds' and worker is None else 'terminal_failure' if done else 'retrying' if backoff
            else 'running' if provider=='sportsgameodds' and worker is not None and getattr(worker,'phase','idle') not in ('idle','waiting_for_cycle')
            else 'receiving' if 'available' in state_values else 'waiting_for_cycle' if 'budget_delayed' in state_values else 'running')
        panels.append(dict(worker_behavior=behavior,
            publication_progress=worker.publication_progress() if hasattr(worker,'publication_progress') else None,
            league_collection=deepcopy(getattr(worker,'sport_states',{})),
            publication_completions=deepcopy(getattr(worker,'publication_completions',[])),
            processing_phase=getattr(worker,'phase',None),next_action=None if latest_issue is None else latest_issue['next_action'],provider=provider,affected_venues=venues,status=summaries,
            source_at=latest,source_age_seconds=age(latest),received_at=received,receipt_age_seconds=age(received),
            last_valid_receipt_at=receipt['at'],last_valid_receipt_basis=receipt['basis'],
            last_book_observation_at=max(observed_sources,key=stamp) if observed_sources else None,last_book_receipt_at=max(observed_receipts,key=stamp) if observed_receipts else None,last_http_received_at=metrics.get('last_received_at'),socket_connected=bool(getattr(worker,'socket',None)) if provider not in ('the_odds_api','sportsgameodds') else None,
            timestamp_meanings=sorted({q['times']['source_time_kind'] for q in quotes}),
            quote_count_scope='diagnostic_cache' if getattr(service,'database_mode',False) else 'current_projection',
            sql_observations=None,quotes=len(quotes),identity_verified=sum(bool(q['binding']['verified']) for q in quotes),
            comparison_eligible=sum(bool(q['comparison']['eligible']) for q in quotes),
            calculation_eligible={k:sum(bool(q.get('calculations',{}).get(k,{}).get('eligible')) for q in quotes) for k in ('raw_difference','arbitrage','ev','sizing')},
            stale=sum(bool(q['stale']) for q in quotes),freshness_policies=[deepcopy(p) for p in {packed(q['freshness_policy']):q['freshness_policy'] for q in quotes if q.get('freshness_policy')}.values()],
            backoff_remaining_seconds=backoff,worker_done=service.tasks[provider].done() if provider in service.tasks else None,
            active_sports=getattr(worker,'active_sports',None),metrics=metrics))
    raw.update(admin_schema='predict-admin-1',observed_at=utc(),sources=panels,
        service_state='running' if service.dispatch else 'stopped' if service.cleanup_complete else 'blocked',
        deadline_remaining_seconds=None if service.deadline is None or service.deadline==float('inf') else max(0,service.deadline-time.monotonic()),
        attendance=bool(store and store.subscribers),
        resources=dict(projection=None if store is None else deepcopy(store.projection_metrics),state_encoded_bytes=None if state is None else encoded_size(state),state_ceiling_bytes=64*1024*1024,
            delivery=None if store is None else dict(owners=len(store.encoded_bodies.owners),readers=len(store.encoded_bodies.readers),
                file_bytes=sum(body.size for body in store.encoded_bodies.owners),**store.encoded_bodies.metrics),
            sampled_rss_bytes=service.sampled_rss,sampled_highwater_rss_bytes=service.peak_rss,rss_ceiling_bytes=service.config['rss_bytes'],
            subscribers=0 if store is None else len(store.subscribers),pending_notices=0 if store is None else sum(q.qsize() for q in store.subscribers),notice_ceiling_per_stream=1,stream_ceiling=8,
            transport_queue_ceiling=64,transport_queue_sample=None,
            reviews=0 if store is None else len(store.leases),issue_records=len(service.issues),issue_encoded_bytes=len(packed(service.issues)),
            issue_record_ceiling=service.config['issue_records'],issue_byte_ceiling=service.config['issue_bytes']),
        recovery=dict(mode='fresh_service_runtime',expires_reviews=True,requires_attended_board=False,reason=service.recovery_reason() if accounting is None else accounting['recovery_reason']),
        historical_issues=[dict(provider='the_odds_api',affected_venues=['novig'],category='query_offering_gap',
            observed_at='2026-10-03T05:21:49.121844+00:00',scope='NCAAF winner / spread / total; Novig and ProphetX query',
            impact='No Novig rows in this exact retained response. ProphetX supplied 322 quotes across 53 events.',credits=3,
            candidate_digest='ad5ffbe226db5f7593c4918fd1a37babb0a4821334b2a636338e9a6e0e34bd23',
            attempt_id='08bb72c1-9396-4eb5-a177-6d25a3b3f72a',provenance='/api/admin/u4-issue',
            next_action='Inspect the retained capture under Data.')])
    return raw


def encoded_size(state):
    """Count canonical wire bytes without allocating two whole response bodies."""
    from app.dashboard.current_contract import byte_count_steps,drain
    return drain(byte_count_steps(state))


def retained_issues(service):
    """Reopen only bounded sanitized operational records, never provider prose."""
    import json
    from .current_policy import SPORTS
    path=service.directory/'issues.json'
    if not path.exists():return []
    if path.is_symlink() or path.stat().st_size>service.config['issue_bytes']:raise ValueError('issue_retention_invalid')
    saved=json.loads(path.read_text())
    if not isinstance(saved,list) or len(saved)>service.config['issue_records']:raise ValueError('issue_retention_invalid')
    result=[]
    for prior in saved:
        if not isinstance(prior,dict) or prior.get('schema') not in ('predict-site-issue-1','predict-site-issue-2'):continue
        venue=prior.get('provider')
        if venue not in (*VENUES,'the_odds_api','sportsgameodds','service'):continue
        scope=prior.get('scope',{})
        if not isinstance(scope,dict) or set(scope)!= {'sports','families'}:continue
        if not isinstance(scope['sports'],list) or not isinstance(scope['families'],list):continue
        if not scope['sports'] or len(scope['sports'])>6 or any(s not in SPORTS for s in scope['sports']) or any(s not in ('moneyline','spread','total') for s in scope['families']):continue
        if any(not isinstance(prior.get(k),str) or not re.fullmatch(r'[a-f0-9-]{36}',prior[k]) for k in ('runtime_id','attempt_id','issue_id')):continue
        if not isinstance(prior.get('candidate_digest'),str) or not re.fullmatch(r'[a-f0-9]{64}',prior['candidate_digest']):continue
        try:
            if stamp(prior['first_at'])>stamp(prior['last_at']):continue
        except (KeyError,ValueError,TypeError):continue
        # Regenerate prose, site and actions from the local vocabulary. Values
        # from disk cannot introduce arbitrary provider text or endpoint URLs.
        row=issue(service,venue,prior.get('category'),prior.get('code'))
        for k in ('runtime_id','attempt_id','issue_id','candidate_digest','first_at','last_at'):row[k]=prior[k]
        row['scope']=deepcopy(scope)
        count=prior.get('occurrences',1);row['occurrences']=count if type(count) is int and 1<=count<=10**9 else 1
        for k in ('credits','reserved_credits','retry_count'):
            number=prior.get(k)
            row[k]=number if type(number) is int and 0<=number<=500 else None if k!='retry_count' else 0
        affected=prior.get('affected_venues',row['affected_venues'])
        if isinstance(affected,list) and affected and len(affected)<=4 and all(v in VENUES for v in affected):row['affected_venues']=affected
        paths=prior.get('healthy_independent_paths',[])
        row['healthy_independent_paths']=[v for v in paths if v in VENUES and v not in row['affected_venues']][:4] if isinstance(paths,list) else []
        result.append(row)
    while len(packed(result))>service.config['issue_bytes']:result.pop(0)
    return result
