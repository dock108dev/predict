"""Read the durable capture path for a prospective official-liquidity campaign."""

from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
import re
from zoneinfo import ZoneInfo

from app.storage.store import stamp

from . import experiment, paper_depth, workspace


EASTERN = ZoneInfo('America/New_York')
HOURS = (24, 168)
MAX_TASKS = 4096
MAX_GROUPS = 168
MAX_EXAMPLES = 48
EXAMPLES_PER_GROUP = 12
VENUES = ('novig', 'kalshi', 'polymarket_us', 'prophetx')
REASON = re.compile(r'[a-z][a-z0-9_]*(?:; [a-z][a-z0-9_]*)*')
REFUSALS = {
    'daily object pacing limit', 'request rate limit', 'insufficient object allowance',
    'unresolved object reservation', 'unresolved provider object reservation',
    'collection paused or rate limited', 'collection stopped or source paused',
    'current account usage evidence unavailable or changed',
    'operational_object_budget', 'sgo_daily_pacing', 'sgo_provider_interval_limit',
    'sgo_account_usage_unreconciled', 'experiment_checkpoint_rate_headroom',
    'experiment_checkpoint_object_headroom',
}


def _reason(value, fallback=None):
    if isinstance(value, str) and (value in REFUSALS or len(value) <= 160 and REASON.fullmatch(value)):
        return value
    return fallback


def _occurrences(db, campaign, leagues, start, end, cutoff):
    return db.execute('''SELECT t.game_id,t.schedule_id,t.target_at,t.deadline_at,t.state AS task_state,
        t.last_reason,t.result_id AS checkpoint_id,g.state AS game_state,g.late_id,
        left(g.event->>'title',160) AS title,g.event->>'league' AS league,kickoff.game_date,d.run_id,
        r.recorded_at AS checkpoint_recorded_at,r.kind='checkpoint' AND r.checkpoint='late'
            AND r.game_id=t.game_id AS checkpoint_matches,
        w.checkpoint_id IS NOT NULL AS commit_present,w.commit_observed_at,
        (w.game_id,w.schedule_id,w.target_at,w.deadline_at,w.checkpoint_recorded_at)=
            (t.game_id,t.schedule_id,t.target_at,t.deadline_at,r.recorded_at)
            AND t.target_at<=w.received_at AND w.received_at<=r.recorded_at
            AND r.recorded_at<=w.commit_observed_at AS commit_matches,
        b.id AS original_id,b.known_at AS original_known_at,b.cutoff_at AS original_cutoff_at,
        s.id AS shadow_id,s.reason AS shadow_reason,s.known_at AS shadow_known_at,
        (s.game_id,s.schedule_id,s.target_at)=(t.game_id,t.schedule_id,t.target_at) AS shadow_scope_matches,
        s.checkpoint_id=t.result_id AS shadow_checkpoint_matches
        FROM public.ev_experiment_task t
        JOIN public.ev_experiment_game g ON (g.id,g.schedule_id)=(t.game_id,t.schedule_id)
        CROSS JOIN LATERAL (SELECT ((g.event->>'starts_at')::timestamptz AT TIME ZONE 'America/New_York')::date AS game_date) kickoff
        JOIN public.paper_campaign c ON c.id=%s AND kickoff.game_date
            BETWEEN (c.payload->>'start_date')::date AND (c.payload->>'end_date')::date
        LEFT JOIN public.paper_campaign_day d ON (d.campaign_id,d.game_date)=(c.id,kickoff.game_date)
        LEFT JOIN public.ev_experiment_record r ON r.id=t.result_id
        LEFT JOIN public.ev_experiment_checkpoint_commit w ON w.checkpoint_id=t.result_id
        LEFT JOIN public.ev_experiment_depth b ON (b.game_id,b.schedule_id,b.target_at,b.kind)=
            (t.game_id,t.schedule_id,t.target_at,'decision')
        LEFT JOIN public.ev_experiment_depth_shadow s ON s.original_id=b.id
        WHERE t.checkpoint='late' AND t.target_at>=%s AND t.target_at<=%s AND g.event->>'league'=ANY(%s)
            AND (%s::timestamptz IS NULL OR t.target_at<%s)
        ORDER BY t.target_at DESC,t.game_id LIMIT %s''',
        (campaign, start, end, leagues, cutoff, cutoff, MAX_TASKS + 1)).fetchall()


def _saved_games(db, rows):
    runs = sorted({row['run_id'] for row in rows if row['run_id']})
    if not runs:
        return {}
    # Each bounded day contributes at most one pinned run. Only extract the
    # game summary already published by replay, never its tickets or books.
    return {(row['run_id'], row['game_id']): row for row in db.execute('''
        SELECT r.id AS run_id,r.recorded_at,r.observed_at,game->>'game_id' AS game_id,
            game->>'schedule_id' AS schedule_id,game->>'target_at' AS target_at,
            game->>'checkpoint_id' AS checkpoint_id,game->>'native_depth_status' AS native_status,
            game->>'native_depth_receipt_id' AS shadow_id,game->'native_source_gaps' AS source_gaps,
            game#>'{native_retention_audit,venues}' AS venue_audit
        FROM public.research_workspace_run r
        CROSS JOIN LATERAL jsonb_array_elements(r.payload#>'{report,games}') game
        WHERE r.id=ANY(%s) AND game->>'game_id'=ANY(%s)''',
        (runs, sorted({row['game_id'] for row in rows})))}


def _exact_saved(row, saved, now):
    if not saved or not saved['target_at'] or saved['recorded_at'] > now:
        return None
    try:
        target = stamp(saved['target_at'])
    except (AttributeError, TypeError, ValueError):
        return None
    if (saved['schedule_id'], target, saved['checkpoint_id']) == (row['schedule_id'], row['target_at'], row['checkpoint_id']):
        return saved
    return None


def _verdict(row, saved, now):
    if row['task_state'] == 'cancelled' or row['game_state'] == 'cancelled':
        return 'cancelled', None, None
    if now <= row['deadline_at']:
        return 'open', None, None
    if row['task_state'] != 'captured':
        refused = row['task_state'] == 'refused' or row['last_reason'] in REFUSALS
        detail = 'sportsbook_refused' if refused else 'sportsbook_not_captured'
        return 'sportsbook_gap', _reason(row['last_reason'], detail), detail
    if not row['checkpoint_id'] or not row['checkpoint_recorded_at']:
        return 'sportsbook_gap', 'sportsbook_checkpoint_missing', 'sportsbook_checkpoint_missing'
    if row['checkpoint_id'] != row['late_id'] or not row['checkpoint_matches']:
        return 'sportsbook_gap', 'sportsbook_checkpoint_invalid', 'sportsbook_checkpoint_invalid'
    if not row['target_at'] <= row['checkpoint_recorded_at'] <= row['deadline_at']:
        return 'sportsbook_gap', 'sportsbook_checkpoint_outside_window', 'sportsbook_checkpoint_outside_window'
    if not row['commit_present']:
        return 'sportsbook_gap', 'sportsbook_commit_missing', 'sportsbook_commit_missing'
    if not row['commit_matches']:
        return 'sportsbook_gap', 'sportsbook_commit_invalid', 'sportsbook_commit_invalid'
    if row['commit_observed_at'] > row['deadline_at']:
        return 'sportsbook_gap', 'sportsbook_commit_late', 'sportsbook_commit_late'
    if row['original_id'] and (row['original_known_at'] > row['target_at']
                               or row['original_cutoff_at'] != row['target_at']):
        return 'native_gap', 'native_original_invalid', 'native_original_invalid'
    if row['shadow_id']:
        if not row['shadow_scope_matches']:
            return 'native_gap', 'native_shadow_invalid', 'native_shadow_invalid'
        if row['shadow_reason']:
            return 'native_gap', _reason(row['shadow_reason'], 'native_shadow_refused'), 'native_shadow_refused'
        if not row['shadow_checkpoint_matches'] or row['shadow_known_at'] > row['target_at']:
            return 'native_gap', 'native_shadow_invalid', 'native_shadow_invalid'
        return 'healthy', None, None

    # Native publications drain asynchronously after T−9. A durable, exact
    # replay pass after the window can attest this evidence was missing then.
    if not saved or saved['observed_at'] <= row['deadline_at']:
        return 'pending_evidence', None, None
    detail = 'native_shadow_missing' if row['original_id'] else 'native_original_missing'
    return 'native_gap', detail, detail


def _count(counts, state):
    counts['tracked'] += 1
    if state.endswith('_gap'):
        counts['issues'] += 1
    elif state == 'pending_evidence':
        counts['open'] += 1
        counts['pending_evidence'] += 1
    else:
        counts[state] += 1


def _counts():
    return Counter(tracked=0, healthy=0, issues=0, open=0, cancelled=0, pending_evidence=0, saved=0)


def _per_venue(summary, saved):
    audit = saved['venue_audit'] or {}
    gaps = saved['source_gaps'] or {}
    for venue in VENUES:
        stats = audit.get(venue) or {}
        # Unsupported venues remain source context and are never a capture
        # incident. Surface ProphetX here only when it contributed candidates.
        venue_gaps = {key: _reason(reason) for key, reason in gaps.items()
                      if key == venue or key in (venue+':moneyline', venue+':spread', venue+':total')}
        if not stats and (venue == 'prophetx' or not any(venue_gaps.values())):
            continue
        result = summary.setdefault(venue, dict(audited_games=0, observed_candidates=0,
                                                full_size_in_band_candidates=0, source_gaps=Counter(),
                                                exclusions=Counter()))
        if stats:
            result['audited_games'] += 1
            for key in ('observed_candidates', 'full_size_in_band_candidates'):
                result[key] += stats.get(key, 0)
            result['exclusions'].update({key: count for key, count in (stats.get('exclusions') or {}).items()
                                         if _reason(key)})
        result['source_gaps'].update({reason for reason in venue_gaps.values() if reason})


def _project(rows, saved_games, now):
    counts, reasons = _counts(), Counter()
    groups, venue_evidence, example_count = {}, {}, 0
    omitted_groups = omitted_examples = False
    for row in rows:
        target = row['target_at'].astimezone(timezone.utc).isoformat()
        group = groups.get(target)
        if group is None and len(groups) < MAX_GROUPS:
            group = groups[target] = dict(target_at=target, deadline_at=row['deadline_at'].astimezone(timezone.utc).isoformat(),
                                          counts=_counts(), reason_counts=Counter(), examples=[], venue_evidence={})
        saved = _exact_saved(row, saved_games.get((row['run_id'], row['game_id'])), now)
        state, reason, detail = _verdict(row, saved, now)
        _count(counts, state)
        replayed = bool(state == 'healthy' and saved and saved['native_status'] == 'official_depth_replayed'
                        and saved['shadow_id'] == row['shadow_id'])
        counts['saved'] += replayed
        if replayed:
            _per_venue(venue_evidence, saved)
        if reason:
            reasons[reason] += 1
        if group is None:
            omitted_groups = True
            omitted_examples |= bool(reason)
            continue
        _count(group['counts'], state)
        if replayed:
            group['counts']['saved'] += 1
            _per_venue(group['venue_evidence'], saved)
        if not reason:
            continue
        group['reason_counts'][reason] += 1
        if example_count >= MAX_EXAMPLES or len(group['examples']) >= EXAMPLES_PER_GROUP:
            omitted_examples = True
            continue
        example = dict(game_id=row['game_id'], title=row['title'], league=row['league'], state=state,
                       reason=reason, detail=detail, saved_state='pending' if row['run_id'] else 'unavailable')
        if state == 'sportsbook_gap':
            example['source'] = 'sportsgameodds'
        if saved:
            example.update(saved_state='published', run_id=row['run_id'], game_date=row['game_date'].isoformat())
        group['examples'].append(example)
        example_count += 1
    return dict(counts=counts, reason_counts=reasons, groups=list(groups.values()), venue_evidence=venue_evidence,
                truncated=dict(groups=omitted_groups, examples=omitted_examples))


def read(db, identity, hours=24, *, at=None):
    if hours not in HOURS:
        raise workspace.SelectionError('Choose a 24-hour or 7-day capture window.')
    now = stamp(at).astimezone(timezone.utc) if at is not None else datetime.now(timezone.utc)
    campaign = db.execute('''SELECT c.payload,r.cutoff_at FROM public.visible_paper_campaign c
        LEFT JOIN public.paper_campaign_retirement r ON r.campaign_id=c.id WHERE c.id=%s''', (identity,)).fetchone()
    if not campaign:
        raise workspace.UnknownSelection('Unknown scheduled experiment.')
    config = campaign['payload']
    result = dict(campaign_id=identity, hours=hours, as_of=now.isoformat())
    if config.get('depth_policy') != paper_depth.NATIVE_CAMPAIGN_POLICY or not config.get('prospective_start_at'):
        return dict(result, available=False, reason='official_prospective_capture_unavailable')

    lead = timedelta(seconds=experiment.LATE_SECONDS)
    day_start = datetime.combine(date.fromisoformat(config['start_date']), time.min, EASTERN) - lead
    day_end = datetime.combine(date.fromisoformat(config['end_date']) + timedelta(days=1), time.min, EASTERN) - lead
    end = min(now, day_end, campaign['cutoff_at'] or now)
    start = max(now-timedelta(hours=hours), day_start, stamp(config['prospective_start_at']))
    rows = _occurrences(db, identity, config['leagues'], start, end, campaign['cutoff_at']) if start <= end else []
    truncated = len(rows) > MAX_TASKS
    rows = rows[:MAX_TASKS]
    projection = _project(rows, _saved_games(db, rows), now)
    projection['truncated']['counts'] = truncated
    return dict(result, available=True, empty=not rows,
                window=dict(start_at=min(start, end).astimezone(timezone.utc).isoformat(),
                            end_at=end.astimezone(timezone.utc).isoformat()), **projection)
