"""Prospective sporting-result admission from durable experiment tickets.

A modeled trade remains a target independently of a Paper send or fill. Passes,
working candidates and browser saves never enter this population.
"""
from datetime import timedelta
from zoneinfo import ZoneInfo

from app.comparison.main_first import POLICY as MAIN_POLICY
from app.storage.store import stamp
from app.storage.verified_paper import POLICY as VERIFIED_POLICY

VERSION = 'durable-experiment-ticket-results-1'
EXCLUDED = 'no_durable_experiment_bet_for_provider_occurrence'
CHANGED = 'ticket_frozen_provider_occurrence_does_not_match_current_schedule'

# The grade's outcome is the evidence for this frozen start. Its head is
# the latest game revision examined, which may describe another start.
GRADE_HEAD_SQL = "COALESCE(grade.payload->>'result_head_id',grade.outcome_id)"
CURRENT_GRADE_JOIN = f"""LEFT JOIN public.paper_first_decision_grade grade ON
          (grade.campaign_id,grade.game_id,grade.schedule_id,grade.target_at,{GRADE_HEAD_SQL})
          =(d.campaign_id,d.game_id,d.schedule_id,d.target_at,g.outcome_id)"""


def _field(db, identity, key):
    """Read checkpoint metadata without decoding its potentially large snapshot."""
    row = db.execute('SELECT payload FROM public.ev_experiment_record WHERE id=%s', (identity,)).fetchone()
    if not row:
        return None
    value = row['payload'].get('value')
    if isinstance(value, dict) and '$ev_checkpoint_envelope' in value:
        value = value['$ev_checkpoint_envelope']['metadata']
    for _ in range(96):
        if not isinstance(value, dict):
            return None
        if set(value) != {'$ev_checkpoint_ref'}:
            return value.get(key)
        row = db.execute('SELECT payload FROM public.ev_experiment_record WHERE id=%s',
                         (value['$ev_checkpoint_ref'],)).fetchone()
        if not row:
            return None
        value = row['payload'].get('value')
    return None


def schedules(db, *, game_id=None, game_ids=None, day=None, verified=None):
    """Unique frozen schedules with recorded modeled or signed execution tickets."""
    # Only the SportsGameOdds result path consumes verified fills. After
    # Stop they may receive ordinary scores but cannot authorize paid reads.
    params = dict(game=game_id, games=game_ids, day=day, paper_policy=[VERIFIED_POLICY, MAIN_POLICY],
                  verified=verified in ('receipt', 'active', 'only'), receipt=verified == 'receipt',
                  legacy=verified != 'only')
    rows = db.execute('''SELECT DISTINCT d.game_id,d.schedule_id,NULL::text checkpoint_id
        FROM public.paper_first_decision d JOIN public.ev_experiment_game g ON g.id=d.game_id
        WHERE %(legacy)s AND d.state='trade' AND jsonb_array_length(COALESCE(d.payload->'tickets','[]'::jsonb))>0
          AND (%(game)s::text IS NULL OR d.game_id=%(game)s)
          AND (%(games)s::text[] IS NULL OR d.game_id=ANY(%(games)s))
        UNION
        SELECT DISTINCT a.game_id,a.schedule_id,NULL::text
        FROM public.execution_order_intent i
        JOIN public.execution_configuration c ON c.id=i.configuration_id
        JOIN public.paper_price_audit_decision a ON a.campaign_id=c.campaign_id
          AND a.ticket_id=i.evidence_reference->>'reference'
        JOIN public.ev_experiment_game g ON g.id=a.game_id
        WHERE %(legacy)s AND i.environment='novig_paper'
          AND i.dispatched_at IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM public.execution_order_event sent
              WHERE sent.intent_id=i.id AND sent.event_key='venue_submission_response'
                AND sent.evidence->'unsent'='true'::jsonb)
          AND (%(game)s::text IS NULL OR a.game_id=%(game)s)
          AND (%(games)s::text[] IS NULL OR a.game_id=ANY(%(games)s))
        UNION
        SELECT DISTINCT g.id,NULL::text,ticket->>'checkpoint_id'
        FROM public.research_workspace_run r
        CROSS JOIN LATERAL jsonb_array_elements(COALESCE(
            r.payload#>'{report,portfolios,all_venues,tickets}','[]'::jsonb)) ticket
        JOIN public.ev_experiment_game g ON g.id=ticket->>'game_id'
        WHERE %(legacy)s AND public.paper_result_is_run(r.payload)
          AND (%(game)s::text IS NULL OR g.id=%(game)s)
          AND (%(games)s::text[] IS NULL OR g.id=ANY(%(games)s))
        UNION
        SELECT a.game_id,a.schedule_id,NULL::text
        FROM public.verified_paper_attempt a
        JOIN public.availability_run r ON r.id=a.run_id
        WHERE %(verified)s AND a.status='filled' AND a.game_id IS NOT NULL
          AND r.settings->>'paper_policy'=ANY(%(paper_policy)s) AND (%(receipt)s OR r.stopped_at IS NULL)
          AND (%(game)s::text IS NULL OR a.game_id=%(game)s)
          AND (%(games)s::text[] IS NULL OR a.game_id=ANY(%(games)s))
        ''', params).fetchall()
    found = set()
    for row in rows:
        schedule_id = row['schedule_id'] or _field(db, row['checkpoint_id'], 'schedule_id')
        if schedule_id:
            found.add((row['game_id'], schedule_id))
    return found


def events(db, *, game_id=None, game_ids=None, day=None, verified=None):
    from . import experiment

    frozen = schedules(db, game_id=game_id, game_ids=game_ids, day=day, verified=verified)
    if not frozen:
        return []
    index = experiment._closure(db, [identity for _, identity in frozen])
    return [dict(game_id=game, schedule_id=identity,
                 event=experiment._value(index[identity], index)['event'])
            for game, identity in sorted(frozen)
            if index[identity]['kind'] == 'schedule' and index[identity]['game_id'] == game
            and (day is None or str(stamp(experiment._value(index[identity], index)['event']['starts_at'])
                 .astimezone(ZoneInfo('America/New_York')).date()) == str(day))]


def occurrence(event):
    return (event['provider'], event['source_event_id'], stamp(event['starts_at']),
            event['league'], event['home'], event['away'])


def reason(db, game, *, verified='active'):
    targets = events(db, game_id=game.get('id') or game['game_id'], verified=verified)
    if any(occurrence(target['event']) == occurrence(game['event']) for target in targets):
        return None
    return CHANGED if targets else EXCLUDED


def schedule(db, game_id, *, at=None):
    """Commit one shared bounded job with the durable ticket transaction."""
    game = db.execute('SELECT * FROM public.ev_experiment_game WHERE id=%s', (game_id,)).fetchone()
    if not game or _cancelled(game) or reason(db, game):
        return False
    _schedule_known(db, game)
    return True


def schedule_execution(db, intent_id):
    """Dispatch commitment includes uncertain sends; known no-send never does."""
    # Signed Paper dispatch belongs to the web actor. Its immutable dispatch
    # evidence is the durable handoff; only the collector may write outcome
    # tasks. Reconciliation picks this commitment up on its next turn.
    allowed = db.execute("""SELECT has_table_privilege('public.ev_experiment_task','INSERT')
        AND has_table_privilege('public.ev_experiment_task','UPDATE') AS allowed""").fetchone()['allowed']
    if not allowed:
        return False
    target = db.execute('''SELECT a.game_id FROM public.execution_order_intent i
        JOIN public.execution_configuration c ON c.id=i.configuration_id
        JOIN public.paper_price_audit_decision a ON a.campaign_id=c.campaign_id
          AND a.ticket_id=i.evidence_reference->>'reference'
        WHERE i.id=%s AND i.environment='novig_paper' AND i.dispatched_at IS NOT NULL''',
        (intent_id,)).fetchone()
    if target:
        return schedule(db, target['game_id'])
    return False


def signed_decisions(db, campaign_id):
    """Signed-only tickets can have a separate modeled pass disposition."""
    return {(row['game_id'], row['schedule_id'], row['target_at'].isoformat()) for row in db.execute('''
        SELECT DISTINCT a.game_id,a.schedule_id,a.target_at FROM public.execution_order_intent i
        JOIN public.execution_configuration c ON c.id=i.configuration_id
        JOIN public.paper_price_audit_decision a ON a.campaign_id=c.campaign_id
          AND a.ticket_id=i.evidence_reference->>'reference'
        WHERE c.campaign_id=%s AND i.environment='novig_paper' AND i.dispatched_at IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM public.execution_order_event sent
              WHERE sent.intent_id=i.id AND sent.event_key='venue_submission_response'
                AND sent.evidence->'unsent'='true'::jsonb)''', (campaign_id,))}


def _schedule_known(db, game):
    from . import experiment

    start = stamp(game['event']['starts_at'])
    target = start + timedelta(seconds=experiment.OUTCOME_OFFSETS[0])
    deadline = target + timedelta(seconds=experiment.OUTCOME_WINDOW_SECONDS)
    # One row per provider occurrence, shared by all tickets/campaigns. Never
    # reset a dispatched task, its attempt limit, or retained result pointer.
    db.execute('''INSERT INTO public.ev_experiment_task
        (game_id,checkpoint,schedule_id,state,target_at,deadline_at)
        VALUES(%s,'outcome',%s,'pending',%s,%s)
        ON CONFLICT(game_id,checkpoint) DO NOTHING''',
        (game['id'], game['schedule_id'], target, deadline))


def _cancelled(game):
    return game['event'].get('status', {}).get('cancelled') is True


def _pause(db, game_id, *, state, reason):
    # A claimed slot may already have dispatched. Do not make it available
    # again if the provider later restores this occurrence.
    return db.execute('''UPDATE public.ev_experiment_task SET state=%s,last_reason=%s,
        slot_index=slot_index+CASE WHEN state IN ('claimed','final') AND attempts>0 THEN 1 ELSE 0 END,
        token=NULL,claimed_at=NULL,updated_at=clock_timestamp()
        WHERE game_id=%s AND checkpoint='outcome'
          AND (state,last_reason) IS DISTINCT FROM (%s,%s)''',
        (state, reason, game_id, state, reason)).rowcount


def _resume(db, task, game, *, at):
    from . import experiment

    index = experiment._closure(db, [task['schedule_id']])
    prior = experiment._value(index[task['schedule_id']], index)['event']
    same_occurrence = occurrence(prior) == occurrence(game['event'])
    slot = task['slot_index'] if same_occurrence else 0
    if same_occurrence and task['state'] in ('final', 'claimed') and task['attempts']:
        slot += 1
    start = stamp(game['event']['starts_at'])
    skipped = task['skipped_windows']
    if task['attempts'] >= len(experiment.OUTCOME_OFFSETS):
        slot = len(experiment.OUTCOME_OFFSETS)
    while (slot < len(experiment.OUTCOME_OFFSETS)
           and start+timedelta(seconds=experiment.OUTCOME_OFFSETS[slot]
                               + experiment.OUTCOME_WINDOW_SECONDS) < at):
        slot += 1
        skipped += 1
    active = slot < len(experiment.OUTCOME_OFFSETS)
    target = start+timedelta(seconds=experiment.OUTCOME_OFFSETS[min(slot, len(experiment.OUTCOME_OFFSETS)-1)])
    return db.execute('''UPDATE public.ev_experiment_task SET state=%s,schedule_id=%s,
        target_at=%s,deadline_at=%s,slot_index=%s,skipped_windows=%s,last_reason=%s,
        token=NULL,claimed_at=NULL,updated_at=clock_timestamp()
        WHERE game_id=%s AND checkpoint='outcome' ''',
        ('pending' if active else 'exhausted', game['schedule_id'], target,
         target+timedelta(seconds=experiment.OUTCOME_WINDOW_SECONDS), slot, skipped,
         'sporting_result_correction_window' if active else 'postgame_followup_exhausted', game['id'])).rowcount


def schedule_changed(db, game, *, at):
    """Revoke an obsolete provider-ID claim without disturbing retained evidence."""
    if why := reason(db, game):
        _pause(db, game['id'], state='excluded', reason=why)
    elif _cancelled(game):
        _pause(db, game['id'], state='cancelled', reason='cancelled')
    else:
        task = db.execute("""SELECT * FROM public.ev_experiment_task
            WHERE game_id=%s AND checkpoint='outcome' FOR UPDATE""", (game['id'],)).fetchone()
        if task:
            _resume(db, task, game, at=at)
        else:
            _schedule_known(db, game)


def verified_outcome_games(db, *, at, leagues):
    """Check only verified jobs that need attention. No work for an empty study."""
    rows = db.execute("""SELECT DISTINCT g.id,g.event
        FROM public.verified_paper_attempt a
        JOIN public.availability_run r ON r.id=a.run_id
        JOIN public.ev_experiment_game g ON g.id=a.game_id
        LEFT JOIN public.ev_experiment_task t ON t.game_id=g.id AND t.checkpoint='outcome'
        WHERE a.status='filled' AND r.settings->>'paper_policy'=ANY(%s)
          AND ((r.stopped_at IS NULL AND g.event->>'league'=ANY(%s)
              AND (t.game_id IS NULL OR (t.state<>'exhausted' AND t.target_at<=%s)))
            OR (r.stopped_at IS NOT NULL AND t.state IN ('pending','claimed','refused')))""",
        ([VERIFIED_POLICY, MAIN_POLICY], list(leagues), at)).fetchall()
    if not rows:
        return []
    current = {row['id']: occurrence(row['event']) for row in rows}
    # Shared tickets still participate in reconciliation. Only matching,
    # currently running verified fills can fund this worker's requests.
    ids = list(current)
    reconcile(db, at=at, game_ids=ids)
    return [t['game_id'] for t in events(db, game_ids=ids, verified='only')
            if t['event']['league'] in leagues and current[t['game_id']] == occurrence(t['event'])]


def reconcile(db, *, at, game_ids=None):
    """Retire old unbet jobs and recover bounded ticket work in one lookup."""
    with db.transaction():
        return _reconcile_locked(db, at=at, game_ids=game_ids)


def _reconcile_locked(db, *, at, game_ids=None):
    from . import experiment

    floor = at-timedelta(seconds=experiment.OUTCOME_OFFSETS[-1] + experiment.OUTCOME_WINDOW_SECONDS)
    rows = db.execute('''SELECT t.*,g.event,g.id,g.schedule_id AS current_schedule_id
        FROM public.ev_experiment_task t
        JOIN public.ev_experiment_game g ON g.id=t.game_id
        WHERE checkpoint='outcome' AND (%s::text[] IS NULL OR t.game_id=ANY(%s))
          AND (t.state IN ('pending','claimed','refused')
          OR (t.state IN ('final','excluded','cancelled') AND t.attempts<%s
            AND (g.event->>'starts_at')::timestamptz>=%s))
        FOR UPDATE OF t SKIP LOCKED''',
        (game_ids, game_ids, len(experiment.OUTCOME_OFFSETS), floor)).fetchall()
    missing = db.execute('''SELECT * FROM public.ev_experiment_game
        WHERE (event->>'starts_at')::timestamptz BETWEEN %s AND %s
          AND (%s::text[] IS NULL OR id=ANY(%s))
          AND NOT EXISTS (SELECT 1 FROM public.ev_experiment_task t
              WHERE t.game_id=ev_experiment_game.id AND t.checkpoint='outcome')''',
        (floor, at+timedelta(days=1), game_ids, game_ids)).fetchall()
    ids = sorted({row['id'] for row in rows + missing})
    if not ids:
        return 0
    # One ticket lookup regardless of unbet roster size. Decode only the
    # small frozen schedules of actual durable tickets, never snapshots.
    eligible = {}
    for target in events(db, game_ids=ids, verified='active'):
        eligible.setdefault(target['game_id'], set()).add(occurrence(target['event']))
    changed = 0
    for row in rows:
        targets = eligible.get(row['id'], set())
        if occurrence(row['event']) not in targets:
            why = CHANGED if targets else EXCLUDED
            changed += _pause(db, row['game_id'], state='excluded', reason=why)
        elif _cancelled(row):
            changed += _pause(db, row['game_id'], state='cancelled', reason='cancelled')
        elif row['state'] in ('final', 'excluded', 'cancelled') or row['schedule_id'] != row['current_schedule_id']:
            game = dict(row, schedule_id=row['current_schedule_id'])
            changed += _resume(db, row, game, at=at)
    for game in missing:
        if not _cancelled(game) and occurrence(game['event']) in eligible.get(game['id'], set()):
            _schedule_known(db, game)
    return changed


def admits(db, source):
    """Exact source ID/start with frozen participant roles; keep explicit disputes."""
    return matching_target(db, source) is not None


def matching_target(db, source):
    game = db.execute("SELECT * FROM public.ev_experiment_game WHERE provider='sportsgameodds' AND source_event_id=%s",
                      (source['event_id'],)).fetchone()
    if not game:
        return None
    return match(events(db, game_id=game['id'], verified='receipt'), source)


def match(targets, source):
    for target in targets:
        if _source_matches(target['event'], source):
            return target
    return None


def _source_matches(event, source):
    return (source.get('event_id') == event['source_event_id']
            and event['provider'] == 'sportsgameodds' and source.get('league') == event['league']
            and source.get('starts_at') and stamp(source['starts_at']) == stamp(event['starts_at'])
            and ((source.get('home'), source.get('away')) == (event['home'], event['away'])
                 or source.get('reason') == 'sporting_result_canonical_role_mapping_changed'))


def receipt_targets(db, sources):
    ids = sorted({source['event_id'] for source in sources})
    if not ids:
        return []
    games = db.execute("""SELECT id FROM public.ev_experiment_game
        WHERE provider='sportsgameodds' AND source_event_id=ANY(%s)""", (ids,)).fetchall()
    return events(db, game_ids=[game['id'] for game in games], verified='receipt') if games else []


def frame_scores(db, frames):
    """Keep lifecycle/odds witnesses, omit unbet normalized score fields."""
    from copy import deepcopy
    from app.collection.sportsgameodds_current_rows import event_record
    from app.normalization.college_registry import sgo_registry

    admitted = []
    registry = None
    scored = [dict(event_id=frame['event_id']) for frame in frames
              if (frame['facts'].get('event_context') or {}).get('scores')
              or (frame['facts'].get('event_context') or {}).get('game_results')]
    targets = receipt_targets(db, scored)
    for frame in frames:
        facts = frame['facts']
        context = facts.get('event_context') or {}
        if context.get('scores') or context.get('game_results'):
            registry = registry or sgo_registry()
            source = dict(context, event_id=facts['event_id'], starts_at=facts['starts_at'])
            canonical = event_record(source, facts['receipt_sha256'], facts['received_at'], registry)
            if not match(targets, dict(event_id=facts['event_id'], league=context['league'],
                                      starts_at=canonical['scheduled_start'], home=canonical['home'],
                                      away=canonical['away'])):
                frame = deepcopy(frame)
                frame['facts']['event_context'].update(scores={}, game_results={})
        admitted.append(frame)
    return admitted


def describe(db, row):
    """Read-only queue/evidence status beside the unchanged frozen ticket."""
    from . import experiment

    game = db.execute('SELECT * FROM public.ev_experiment_game WHERE id=%s', (row['game_id'],)).fetchone()
    task = db.execute("SELECT state,last_reason FROM public.ev_experiment_task WHERE game_id=%s AND checkpoint='outcome'",
                      (row['game_id'],)).fetchone()
    index = experiment._closure(db, [row['schedule_id']])
    event = experiment._value(index[row['schedule_id']], index)['event']
    why = (CHANGED if occurrence(game['event']) != occurrence(event) else
           task['last_reason'] if task else 'sporting_result_not_yet_retained')
    result_id = retained_outcome(db, event, game['outcome_id'])
    if result_id:
        retained = experiment._closure(db, [result_id])
        source = experiment._value(retained[result_id], retained)['data'].get('source_result') or {}
        if source.get('reason'):
            why = source['reason']
    return dict(policy=VERSION, state='excluded' if why == CHANGED else task['state'] if task else 'pending',
                reason=why, schedule_id=row['schedule_id'], provider=event['provider'],
                source_event_id=event['source_event_id'], starts_at=event['starts_at'], result_id=result_id,
                evidence_url='/api/research/workspace/result-evidence/' + result_id if result_id else None)


def retained_outcome_value(db, event, head):
    """Newest immutable observation of this exact frozen occurrence."""
    from . import experiment

    while head:
        retained = experiment._closure(db, [head])
        value = experiment._value(retained[head], retained)
        source = value['data'].get('source_result') or {}
        if _source_matches(event, source):
            return head, value
        head = value.get('supersedes_id')
    return None, None


def retained_outcome(db, event, head):
    identity, _ = retained_outcome_value(db, event, head)
    return identity
