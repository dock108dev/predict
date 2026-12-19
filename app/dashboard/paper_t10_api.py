"""Read the committed T−10 trail without touching acquisition."""

from datetime import datetime, timezone

from aiohttp import web

from app.owned_work import joined_thread
from app.storage.acquisition_snapshot import pull_failure_reason
from app.storage.paper_t10_trail import assessment_clocks
from app.storage.store import connect, exact_time, stamp
from .local_security import HEADERS, PublicRequestError
from .pipeline import serial


LIMIT = 100
TRACE_COLUMNS = """t.window_evidence,d.state AS decision,d.reason AS decision_reason,g.schedule_id AS current_schedule_id,
    d.deadline_at AS decision_deadline_at,
    capture.state AS capture_state,capture.target_at AS capture_target_at,
    capture.deadline_at AS capture_deadline_at,capture.last_reason AS capture_reason,
    failed.id AS capture_attempt_id,failed.recorded_at AS capture_recorded_at,
    (failed.attempt->>'dispatched')::boolean AS capture_dispatched,
    failed.attempt->>'at' AS capture_failed_at,failed.details->>'pull_id' AS capture_pull_id,
    failed.timings->>'usage_requested_at' AS capture_usage_requested_at,
    failed.timings->>'usage_ready_at' AS capture_usage_ready_at,
    CASE WHEN failed.admission IS NOT NULL THEN jsonb_strip_nulls(jsonb_build_object(
        'reason_code',failed.admission->>'reason_code',
        'fact',failed.admission->>'fact',
        'usage_observed_at',failed.admission->>'usage_observed_at'))
    END AS capture_account_admission"""
TRACE_JOINS = """LEFT JOIN public.paper_first_decision d USING (campaign_id,game_id,schedule_id,target_at)
    LEFT JOIN public.ev_experiment_task capture ON
        (capture.game_id,capture.schedule_id,capture.target_at,capture.checkpoint)=
        (t.game_id,t.schedule_id,t.target_at,'late')
    LEFT JOIN LATERAL (
        SELECT r.id,r.recorded_at,attempt.value AS attempt,details.value AS details,
            COALESCE(timing_blob.payload->'value',details.value->'timings') AS timings,
            COALESCE(admission_blob.payload->'value',details.value->'account_admission') AS admission
        FROM public.ev_experiment_record r
        LEFT JOIN public.ev_experiment_record attempt_blob
            ON attempt_blob.id=r.payload#>>'{value,$ev_checkpoint_ref}' AND attempt_blob.kind='blob'
        CROSS JOIN LATERAL (SELECT COALESCE(attempt_blob.payload->'value',r.payload->'value')) attempt(value)
        LEFT JOIN public.ev_experiment_record details_blob
            ON details_blob.id=attempt.value#>>'{details,$ev_checkpoint_ref}' AND details_blob.kind='blob'
        CROSS JOIN LATERAL (SELECT COALESCE(details_blob.payload->'value',attempt.value->'details')) details(value)
        LEFT JOIN public.ev_experiment_record timing_blob
            ON timing_blob.id=details.value#>>'{timings,$ev_checkpoint_ref}' AND timing_blob.kind='blob'
        LEFT JOIN public.ev_experiment_record admission_blob
            ON admission_blob.id=details.value#>>'{account_admission,$ev_checkpoint_ref}' AND admission_blob.kind='blob'
        WHERE r.game_id=t.game_id AND r.kind='attempt' AND r.checkpoint='late'
            AND attempt.value->>'schedule_id'=t.schedule_id
        ORDER BY r.recorded_at DESC,r.id DESC LIMIT 1
    ) failed ON true"""
FILTERS = {
    "event_id": "g.source_event_id",
    "campaign_id": "t.campaign_id",
    "game_id": "t.game_id",
    "schedule_id": "t.schedule_id",
    "target_at": "t.target_at",
    "source_start": """(SELECT COALESCE(s.payload#>>'{value,starts_at}',
        b.payload#>>'{value,starts_at}')::timestamptz FROM public.ev_experiment_record s
        LEFT JOIN public.ev_experiment_record b
          ON b.id=s.payload#>>'{value,$ev_checkpoint_ref}' AND b.kind='blob'
        WHERE s.id=t.schedule_id)""",
}


def project_trace(row):
    evidence = row.pop('window_evidence') or {}
    row['first_assessment'] = evidence.get('first_assessment')
    row['first_current_production'] = evidence.get('first_current_production')
    latest = None
    read_failure = evidence.get('latest_read_failure')
    if assessment := evidence.get('assessment'):
        witness = dict(checked_at=evidence['checked_at'], clocks=assessment_clocks(evidence.get('clocks')),
                       assessment=assessment, reasons=assessment.get('reasons', evidence.get('reasons')))
        if assessment['state'] == 'read_failed':
            read_failure = read_failure or witness
        elif 'matched' in assessment:
            latest = witness
    row.update(latest_assessment=latest, latest_read_failure=read_failure,
               latest_window_disposition=evidence.get('latest_disposition'))
    if latest and 'current_production_count' in latest['assessment']:
        attempts = row['book_attempts']
        offer_commit, deadline = row['offer_committed_at'], row['valid_until']
        if row['first_current_production']:
            production = 'current_production_seen'
        elif row['venue'] == 'novig' and offer_commit and deadline and offer_commit >= deadline:
            production = 'book_expired_before_offer_commit'
        elif row['venue'] == 'novig' and offer_commit:
            production = 'offer_committed_without_current_book_and_reference'
        elif any(attempt[5] for attempt in attempts):
            production = 'book_validated_offer_commit_unobserved'
        elif any(attempt[2] for attempt in attempts):
            production = 'book_requested_no_accepted_book'
        elif attempts:
            production = 'selected_book_request_not_started'
        else:
            production = 'book_attempt_unobserved'
        row['production_disposition'] = production
    for sample in (row['first_assessment'], read_failure):
        if sample and 'clocks' in sample:
            sample['clocks'] = assessment_clocks(sample['clocks'])
    if row['decision'] == 'trade':
        state = 'qualified_and_committed'
    elif row['decision'] is None and row['schedule_id'] != row['current_schedule_id']:
        state = 'schedule_superseded'
    elif row['decision_reason'] == 'game_already_has_recorded_bet':
        state = 'game_occupied'
    elif latest:
        if row['decision_deadline_at'] and stamp(latest['checked_at']) >= row['decision_deadline_at']:
            state = 'assessment_finished_after_kickoff'
        else:
            state = ('assessed_with_qualifying_offer' if latest['assessment']['qualified']
                     else 'assessed_in_window_no_qualifying_offer')
    elif read_failure:
        state = 'committed_input_read_failed'
    elif row['decision_reason'] in ('pregame_window_closed_without_trade', 'dashboard_read_window_missed'):
        state = 'window_closed_with_no_recorded_assessment'
    elif row['decision']:
        state = 'decision_recorded'
    else:
        state = 'awaiting_assessment'
    row['assessment_state'] = state
    capture = {name.removeprefix('capture_'): row.pop(name) for name in tuple(row) if name.startswith('capture_')}
    if capture['reason']:
        capture['reason'] = pull_failure_reason(capture['reason'])
    capture['disposition'] = capture['state']
    if (capture['state'] in ('pending', 'claimed') and capture['deadline_at']
            and datetime.now(timezone.utc) > capture['deadline_at']):
        capture['disposition'] = 'deadline_elapsed'
    row['protected_capture'] = capture if capture['state'] or capture['attempt_id'] else None
    return row


def _filters(query):
    if (set(query) - FILTERS.keys() or any(not value or len(value) > 256 for value in query.values())
            or "event_id" in query and "game_id" in query):
        raise PublicRequestError("Choose a valid T−10 game or decision.")
    selected = dict(query)
    for key in ("target_at", "source_start"):
        if key in selected:
            try:
                exact_time(selected[key])
                selected[key] = stamp(selected[key])
            except (ValueError, ArithmeticError):
                raise PublicRequestError("Choose a valid T−10 time with a time zone.") from None
    return selected


def read(db, query):
    conditions = [FILTERS[name] + "=%s" for name in query]
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    rows = db.execute(
        f"""SELECT t.campaign_id,t.game_id,t.schedule_id,t.target_at,
                   g.source_event_id,g.event->>'title' title,g.event->>'league' league,
                   t.sportsbook_received_at,t.sportsbook_written_at,t.working_disposition,
                   t.venue,t.market_id,t.request_market_id,t.request_selected_at,t.request_started_at,
                   t.response_at,t.http_status,t.valid_until,t.not_started_reason,t.match_status,
                   t.offer_revision,t.offer_committed_at,t.decision_read_at,t.decision_committed_at,
                   t.posted_odds,t.confirmation_state,t.skip_reason,t.missing_stage,t.book_attempts,
                   {TRACE_COLUMNS}
            FROM public.paper_t10_trail t {TRACE_JOINS} JOIN public.ev_experiment_game g ON g.id=t.game_id"""
        + where
        + """ ORDER BY t.target_at DESC,t.campaign_id,t.game_id,t.schedule_id LIMIT %s""",
        (*query.values(), LIMIT + 1),
    ).fetchall()
    return dict(rows=[project_trace(row) for row in rows[:LIMIT]], truncated=len(rows) > LIMIT, provider_requests=0)


def mount(app):
    async def trail(request):
        query = _filters(request.query)

        def read_only():
            with connect() as db, db.transaction():
                db.execute("SET TRANSACTION READ ONLY")
                db.execute("SET LOCAL statement_timeout='5s'")
                return read(db, query)

        value = await joined_thread(__name__, "paper_t10_read_after_cancellation", read_only)
        return web.json_response(serial(value), headers=HEADERS)

    app.router.add_get("/api/admin/t-10", trail)
