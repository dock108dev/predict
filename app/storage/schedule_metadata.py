"""Explicit schedule metadata ordering; book clocks never rank event facts.

Legacy derived starts without their own witness cannot authorize reconciliation.
All projections are detached; stored source statements and quote clocks survive.
"""
from copy import deepcopy
from .store import hashed, exact_time

VERSION = 'predict-schedule-metadata-1'


def core(event):
    identity={k:event.get(k) for k in ('id','sport','competition','home','away',
        'participants','game_number','original_start','replacement_game_id','shared_provider_ids','source_participant_roles')}
    identity['native_witness_ids']=sorted({hashed({k:fact.get(k) for k in
        ('id','source_id','source_provider','main_game_event_ticker','home_team_id','away_team_id')})
        for fact in event.get('observed_identity_facts',[])})
    return hashed(identity)


def witness(event):
    value=event.get('schedule_metadata')
    if not isinstance(value,dict) or value.get('version')!=VERSION:return None
    try:
        if value['revision']!=hashed({k:v for k,v in value.items() if k!='revision'}):return None
        if exact_time(value['start'])!=exact_time(event['scheduled_start']):return None
        if value['native_event_id']!=event['id'] or not value['authority'] or not value['proofs']:return None
        if value.get('received_at') is None:
            if value.get('evidence_class')!='retained_exact_sql_snapshot':return None
            exact_time(value['observed_no_later_than'])
            if any(not p.get('snapshot_sha256') or not p.get('path') for p in value['proofs']):return None
        else:
            exact_time(value['received_at'])
            if any(not p.get('body_sha256') or not p.get('path') or
                   exact_time(p['received_at'])<exact_time(value['received_at']) for p in value['proofs']):return None
    except (KeyError,TypeError,ValueError):return None
    return value


def binding(event):
    return dict(version=VERSION,native_event_id=event['id'],core=core(event),
        original_start=event['scheduled_start'],metadata=deepcopy(witness(event)))


def before(old,new):
    """An earlier snapshot bounds observation time; it is not a source receipt."""
    upper=old.get('received_at') or old.get('observed_no_later_than')
    lower=new.get('received_at')
    return bool(upper and lower and exact_time(upper)<exact_time(lower))


def retained_binding(previous,event,contract,*,captured_at,path,snapshot_sha256,contract_revision):
    """Recover a lost binding only from an exact prior contract/event capture."""
    current=witness(event)
    if (current is None or not current.get('received_at') or core(previous)!=core(event)
            or previous.get('conflicting_duplicate') or previous.get('occurrence_conflict')
            or event.get('schedule_conflict') or current['authority'][0]!='kalshi'
            or 'schedule_binding' in contract.get('comparison_source_metadata',{})
            or exact_time(contract['market_identity']['scheduled_start'])!=exact_time(previous['scheduled_start'])
            or exact_time(previous['scheduled_start'])==exact_time(event['scheduled_start'])
            or exact_time(captured_at)>=exact_time(current['received_at'])):return None
    facts=previous.get('observed_identity_facts',[])
    if (not facts or any(not fact.get('id') or not fact.get('start_date') for fact in facts)
            or len({fact['id'] for fact in facts})!=1
            or any(exact_time(fact['start_date'])!=exact_time(previous['scheduled_start']) for fact in facts)
            or current['authority']!=['kalshi','milestone',facts[0]['id']]):return None
    metadata=dict(version=VERSION,native_event_id=previous['id'],authority=deepcopy(current['authority']),
        start=previous['scheduled_start'],received_at=None,observed_no_later_than=captured_at,
        evidence_class='retained_exact_sql_snapshot',proofs=[dict(path=path,snapshot_sha256=snapshot_sha256,
            event_revision=hashed(previous),contract_revision=contract_revision,
            native_identity_facts=deepcopy(facts))])
    metadata['revision']=hashed(metadata)
    return binding(dict(previous,schedule_metadata=metadata))


def _same_sgo_participants(previous, incoming):
    from app.collection.native_trading_identity import _roles

    if any(previous.get(key) != incoming.get(key) for key in ('game_number', 'replacement_game_id')):
        return False
    for role in ('home', 'away'):
        a, b = ((row.get('participant_evidence') or {}).get(role, {}).get('typed_id')
                for row in (previous, incoming))
        if a and b and a != b:
            return False
    prior, _ = _roles(previous, 'sportsgameodds')
    current, _ = _roles(incoming, 'sportsgameodds')
    return prior == current and all(current.values()) and len(set(current.values())) == 2


def choose(previous, incoming, *, observed_at=None):
    """Select independently observed event metadata, or retain a bounded refusal."""
    if previous is None:return incoming
    old,new=witness(previous),witness(incoming)
    same=exact_time(previous['scheduled_start'])==exact_time(incoming['scheduled_start'])
    conflict=previous.get('schedule_conflict') or {}
    observation=conflict.get('observed_before')
    if (new and old is None and observation and core(previous)==core(incoming)
            and not previous.get('occurrence_conflict') and not previous.get('conflicting_duplicate')
            and new['authority']==['the_odds_api','event',incoming['id']]
            and new.get('received_at') and exact_time(new['received_at'])>exact_time(observation['at'])
            and observation.get('core')==core(previous)
            and all(v is None or v.get('authority')==new['authority'] for v in conflict.get('witnesses',[]))):
        # A fresh provider receipt follows an actual local observation of the
        # legacy conflict. This supplies the missing ordering without treating
        # a quote clock or a retrospective replay time as metadata authority.
        result=deepcopy(incoming)
        result['schedule_recovery']=dict(reason='fresh_metadata_after_observed_legacy_conflict',
            prior=deepcopy(conflict),prior_start=previous['scheduled_start'])
        return result
    same_authority = bool(old and new and old['authority'] == new['authority'])
    same_core = core(previous) == core(incoming)
    if same_authority and old['authority'][:2] == ['sportsgameodds', 'event']:
        if old.get('received_at') and new.get('received_at') and exact_time(new['received_at']) < exact_time(old['received_at']):
            return previous
        # Role refinement plus a newer schedule clock can describe the same
        # occurrence even when a former source-local name acquired an ID.
        same_core = same_core or _same_sgo_participants(previous, incoming)
    if same_authority and old.get('received_at') and new.get('received_at') and same_core:
        a,b=exact_time(old['received_at']),exact_time(new['received_at'])
        if b<a:return previous
        if b>a:return incoming
        if same and not previous.get('schedule_conflict'):return incoming
        reason='schedule_equal_metadata_conflict'
    elif same and not previous.get('schedule_conflict'):
        # An unproved repeated book cannot replace a retained metadata witness.
        return previous if old and not new else incoming
    elif new and not old and not previous.get('schedule_conflict'):
        # New authentic metadata may replace a legacy shared row, but older
        # contracts still need their own witness before their date can project.
        return incoming
    else:reason='schedule_metadata_order_unverified'
    value=deepcopy(previous)
    value['schedule_conflict']=dict(reason=reason,starts=sorted(set([
        previous['scheduled_start'],incoming['scheduled_start']])),
        witnesses=[deepcopy(old),deepcopy(new)])
    if old is None and core(previous)==core(incoming):
        if observation:
            value['schedule_conflict']['observed_before']=deepcopy(observation)
        elif observed_at is not None:
            exact_time(observed_at)
            value['schedule_conflict']['observed_before']=dict(at=observed_at,core=core(previous),
                event_revision=hashed(previous),evidence_class='local_conflict_observation')
    return value


def project(event, contract):
    """Reconcile a proved revision of the same event; preserve original binding."""
    try:return _project(event,contract)
    except (AttributeError,KeyError,TypeError,ValueError):
        # Malformed comparison metadata belongs to catalog's isolated validator;
        # one bad contract cannot turn a coherent SQL capture into a global fault.
        return deepcopy(contract)


def reviewed_prior_roles(event, prior, correction):
    from .sgo_schedule_review import review

    league, event_id = event['competition'], event['id']
    entry = review(event_id, league, at=correction['effective_at'])
    if not entry or any(event[role] != entry['canonical_roles'][role] for role in ('home', 'away')):
        return None, {}
    original_roles = {role: f'sportsgameodds:{league}:{event_id}:{role}' for role in ('home', 'away')}
    current_roles = {event[role]: original_roles[role] for role in ('home', 'away')}
    original = dict(event, **original_roles,
        participants={name: current_roles[team] for name, team in event['participants'].items()})
    if core(original) != prior['core']:
        return None, {}
    return original, {old: new for new, old in current_roles.items()}


def _project(event, contract):
    value=deepcopy(contract)
    if event.get('schedule_conflict'):return value
    market=value['market_identity']
    if exact_time(market['scheduled_start'])==exact_time(event['scheduled_start']):return value
    meta=value.get('comparison_source_metadata',{})
    prior=meta.get('schedule_binding',{})
    old=prior.get('metadata');new=witness(event)
    correction=(new or {}).get('reviewed_correction')
    participant_map={}
    recorded_event=event
    if prior.get('core')!=core(event) and correction:
        recorded_event,participant_map=reviewed_prior_roles(event,prior,correction)
        if recorded_event is None:return value
    # Validate the retained earlier witness against the earlier derived start.
    original=dict(recorded_event,scheduled_start=market['scheduled_start'],schedule_metadata=old)
    if (prior.get('version')!=VERSION or prior.get('native_event_id')!=event['id']
            or prior.get('core')!=core(recorded_event) or witness(original) is None or new is None
            or old['authority']!=new['authority']):return value
    reason='newer_same_source_event_metadata'
    if correction:
        from .sgo_schedule_review import correct

        reviewed = correct(original, at=correction['effective_at'])
        source = correction['original']
        retained_same_schedule = (exact_time(old['start']) == exact_time(source['start'])
                                  and before(old, source))
        if (exact_time(reviewed['scheduled_start']) != exact_time(event['scheduled_start'])
                and not retained_same_schedule):
            return value
        reason='reviewed_official_kickoff'
    elif not before(old,new):
        return value
    market['scheduled_start']=event['scheduled_start']
    if participant_map:
        from app.comparison.event_links import provider_key
        from app.dashboard.session_projection import stable

        for selection in [value['selection'], *value['outcome_selections']]:
            selection['participant']=participant_map.get(selection['participant'],selection['participant'])
        value['anchor_participant']=participant_map.get(value['anchor_participant'],value['anchor_participant'])
        market['event']=provider_key('sportsgameodds',event)
        market['outcome_set']=stable(value['outcome_selections'])
    meta['schedule_reconciliation']=dict(version=VERSION,reason=reason,
        original_derived_start=prior['original_start'],current_derived_start=event['scheduled_start'],
        original_metadata_revision=old['revision'],current_metadata=deepcopy(new),
        **({'participant_reconciliation': participant_map} if participant_map else {}))
    return value


def diagnostic(record):
    try:return _diagnostic(record)
    except (AttributeError,KeyError,TypeError,ValueError):return None


def _diagnostic(record):
    event=record['event'];market=record['market_identity'];source=record['quote']['source']
    if event.get('schedule_conflict'):reason=event['schedule_conflict']['reason']
    elif exact_time(market['scheduled_start'])!=exact_time(event['scheduled_start']):
        reason='schedule_binding_unverified'
    else:return None
    missing=dict(schedule_equal_metadata_conflict='Authoritative later correction resolving contradictory same-clock schedule witnesses',
        schedule_metadata_order_unverified='Common schedule authority, compatible occurrence facts and proven metadata order',
        schedule_binding_unverified='Original contract schedule witness and ordered current event witness')
    return dict(reason=reason,provider=source['provider'],native_event_id=source['native_event_id'],
        native_market_id=source['native_market_id'],native_outcome_id=source['native_outcome_id'],
        event_start=event['scheduled_start'],market_start=market['scheduled_start'],
        missing_fact=missing[reason])
