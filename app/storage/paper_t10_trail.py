"""Small, transactional witnesses for the campaign's working offer and decision."""

from datetime import timedelta
from functools import wraps

from psycopg.errors import InsufficientPrivilege, SerializationFailure, UndefinedTable
from psycopg.types.json import Jsonb

from .native_trading_values import dashboard_execution_until
from .receipt_audit import optional_write
from .store import stamp


KEY = 'campaign_id,game_id,schedule_id,target_at'
LEAD = timedelta(minutes=10)
UPDATES_CHANNEL = 'predict_paper_pregame'
ASSESSMENT_CLOCKS = ('woke_at', 'due_selected_at', 'snapshot_at', 'input_read_started_at', 'input_read_finished_at')
# Include the ordinary and early checkpoint working pages before a decision.
LOOKAHEAD = timedelta(hours=24)
OCCURRENCES = """
    SELECT c.id AS campaign_id,g.id AS game_id,g.schedule_id,occurrence.target_at,
        g.source_event_id,occurrence.source_starts_at,campaign.win25
    FROM public.ev_experiment_game g
    LEFT JOIN public.pregame_clock clock ON (clock.source_event_id,clock.source_starts_at)=
        (g.source_event_id,(g.event->>'starts_at')::timestamptz)
    CROSS JOIN LATERAL (
        SELECT (g.event->>'starts_at')::timestamptz AS source_starts_at,
               COALESCE(clock.starts_at,(g.event->>'starts_at')::timestamptz)-%(lead)s AS target_at
    ) occurrence
    JOIN public.paper_campaign c ON (occurrence.source_starts_at AT TIME ZONE 'America/New_York')::date
        BETWEEN (c.payload->>'start_date')::date AND (c.payload->>'end_date')::date
        OR (c.payload->>'experiment_policy'=%(novig_policy)s AND c.payload->>'variant'='win_25')
    CROSS JOIN LATERAL (
        SELECT COALESCE(c.payload->>'experiment_policy'=%(novig_policy)s
                        AND c.payload->>'variant'='win_25',false) AS win25
    ) campaign
    CROSS JOIN public.paper_first_decision_epoch epoch
    LEFT JOIN public.paper_campaign_retirement retired ON retired.campaign_id=c.id
    WHERE g.provider='sportsgameodds' AND g.source_event_id=ANY(%(events)s)
        AND g.state<>'cancelled' AND epoch.singleton
        AND CASE WHEN campaign.win25 THEN
            c.payload->>'depth_policy'=%(live_policy)s
            AND occurrence.target_at<=%(at)s+%(book_lead)s AND %(at)s<occurrence.target_at+%(lead)s
            AND %(at)s>=(c.payload->>'activation_at')::timestamptz
            AND %(at)s<(c.payload->>'expires_at')::timestamptz
            AND (NOT (c.payload ? 'previous_experiment_id')
                OR occurrence.target_at>=(c.payload->>'activation_at')::timestamptz)
            AND (retired.cutoff_at IS NULL OR %(at)s<retired.cutoff_at)
        ELSE
            occurrence.target_at>=epoch.board_active_at
            AND occurrence.target_at BETWEEN %(at)s - interval '10 seconds' AND %(at)s + %(lookahead)s
            AND occurrence.target_at>=(c.payload->>'prospective_start_at')::timestamptz
            AND c.created_at<=occurrence.target_at AND c.payload->>'depth_policy'=%(policy)s
            AND (retired.cutoff_at IS NULL OR occurrence.target_at<retired.cutoff_at)
        END
        AND c.payload->'leagues' ? (g.event->>'league')
        AND NOT EXISTS (SELECT 1 FROM public.paper_campaign revision WHERE revision.payload->>'supersedes'=c.id)
"""


def _scope(events, at):
    from app.collection.novig_experiment_depth import BOOK_FRESH_SECONDS
    from app.research.paper_campaigns import NOVIG_WEEK
    from app.research.paper_depth import LIVE_NET_POLICY, NATIVE_CAMPAIGN_POLICY

    return dict(events=sorted(events), at=stamp(at), lead=LEAD, lookahead=LOOKAHEAD,
                policy=NATIVE_CAMPAIGN_POLICY, live_policy=LIVE_NET_POLICY, novig_policy=NOVIG_WEEK,
                book_lead=timedelta(seconds=BOOK_FRESH_SECONDS))


def _optional_trail(boundary):
    """Study diagnostics must not queue a market writer behind a study lock."""
    def decorate(write):
        # Acquisition can run without the optional research tables or
        # permission to observe them. Only this diagnostic is disposable.
        @optional_write(boundary, concurrent_errors=(SerializationFailure,),
                        unavailable_errors=(UndefinedTable, InsufficientPrivilege))
        @wraps(write)
        def bounded(db, *args, **kwargs):
            previous = db.execute("SELECT current_setting('lock_timeout') AS value").fetchone()['value']
            db.execute("SET LOCAL lock_timeout='25ms'")
            # On an error the enclosing savepoint restores the previous value.
            result = write(db, *args, **kwargs)
            db.execute("SELECT set_config('lock_timeout',%s,true)", (previous,))
            return result
        return bounded
    return decorate


@_optional_trail('paper_t10_sportsbook')
def record_sportsbook(db, occurrences, *, received_at, at):
    if not occurrences:
        return
    events, starts = zip(*occurrences, strict=True)
    db.execute(f"""
        INSERT INTO public.paper_t10_trail AS trail ({KEY},sportsbook_received_at,
            sportsbook_written_at,working_disposition)
        SELECT {KEY},%(received)s,clock_timestamp(),'working_admitted' FROM ({OCCURRENCES}) scope
        WHERE (scope.source_event_id,scope.source_starts_at) IN
            (SELECT * FROM unnest(%(events)s::text[],%(starts)s::timestamptz[]))
        ON CONFLICT ({KEY}) DO UPDATE SET sportsbook_received_at=excluded.sportsbook_received_at,
            sportsbook_written_at=excluded.sportsbook_written_at,working_disposition=excluded.working_disposition
        WHERE trail.decision_committed_at IS NULL
            AND (trail.sportsbook_received_at IS NULL OR trail.sportsbook_received_at<excluded.sportsbook_received_at)
    """, dict(_scope(events, at), events=list(events), starts=list(starts), received=stamp(received_at)))


def receipt_facts(book):
    """Read the actual book HTTP witness, when the venue recorded one."""
    for receipt in book.get('receipts', ()):
        if receipt.get('received_at') == book.get('received_at'):
            return receipt.get('requested_at') or receipt.get('started_at'), receipt.get('status')
    return book.get('request_started_at'), book.get('http_status')


@_optional_trail('paper_t10_offer')
def record_offer(db, offers, *, at):
    # A request or decision may update this diagnostic row after native
    # publication takes its repeatable-read snapshot. The savepoint keeps
    # that conflict from rolling back the exact quote and its notification.
    if not offers:
        return
    db.execute(f"""
        WITH images AS (
            SELECT * FROM jsonb_to_recordset(%(offers)s) AS image(event_id text,starts_at timestamptz,
                venue text,market_id text,started_at timestamptz,response_at timestamptz,http_status smallint,
                valid_until timestamptz,match_status text,revision text,posted_odds text,reference_present boolean)
        )
        INSERT INTO public.paper_t10_trail AS trail ({KEY},venue,market_id,request_started_at,response_at,
            http_status,valid_until,match_status,offer_revision,offer_committed_at,posted_odds)
        SELECT {KEY},image.venue,image.market_id,image.started_at,image.response_at,image.http_status,
               image.valid_until,image.match_status,image.revision,clock_timestamp(),image.posted_odds
        FROM ({OCCURRENCES}) scope
        JOIN LATERAL (
            SELECT * FROM images candidate
            WHERE (scope.source_event_id,scope.source_starts_at)=(candidate.event_id,candidate.starts_at)
              AND (NOT scope.win25 OR candidate.venue='novig')
            ORDER BY (candidate.posted_odds IS NOT NULL) DESC,
                     candidate.reference_present DESC NULLS LAST,candidate.response_at DESC,candidate.revision DESC
            LIMIT 1
        ) image ON true
        ON CONFLICT ({KEY}) DO UPDATE SET venue=excluded.venue,market_id=excluded.market_id,
            response_at=excluded.response_at,valid_until=excluded.valid_until,match_status=excluded.match_status,
            offer_revision=excluded.offer_revision,offer_committed_at=excluded.offer_committed_at,
            posted_odds=excluded.posted_odds,
            request_started_at=COALESCE(excluded.request_started_at,
                CASE WHEN (trail.market_id,trail.response_at)=(excluded.market_id,excluded.response_at)
                     THEN trail.request_started_at END),
            http_status=COALESCE(excluded.http_status,
                CASE WHEN (trail.market_id,trail.response_at)=(excluded.market_id,excluded.response_at)
                     THEN trail.http_status END)
        WHERE trail.decision_committed_at IS NULL
    """, dict(_scope({item['event_id'] for item in offers}, at), offers=Jsonb(offers)))


def committed_observations(db, games, *, at):
    """Find the last priced exact head even when it cannot enter paper sizing."""
    if not games:
        return {}
    events, starts = zip(*games, strict=True)
    rows = db.execute("""
        SELECT game.event_id,game.starts_at,head.*
        FROM unnest(%s::text[],%s::timestamptz[]) game(event_id,starts_at)
        CROSS JOIN LATERAL (
            SELECT o.id AS offer_id,o.snapshot_id AS revision,o.venue,o.native_market_id AS market_id,
                o.family,s.payload#>>'{row,selection_label}' AS selection_label,
                s.payload#>>'{row,line}' AS line,o.published_at AS offer_published_at,
                COALESCE(s.payload#>>'{row,display,posted_odds}',
                         s.payload#>>'{dashboard_last_known,saved_price,odds}') AS posted_odds,
                CASE WHEN s.payload#>>'{row,display,posted_odds}' IS NOT NULL
                    THEN o.book#>>'{levels,0,quantity}'
                    ELSE s.payload#>>'{dashboard_last_known,saved_price,observed_quantity}'
                END AS observed_quantity,
                CASE WHEN s.payload#>>'{row,display,posted_odds}' IS NOT NULL
                    THEN s.payload#>>'{row,display,fair_odds}' END AS recorded_fair_odds,
                CASE WHEN s.payload#>>'{row,display,posted_odds}' IS NOT NULL THEN o.snapshot_id
                    ELSE s.payload#>>'{dashboard_last_known,saved_price,revision}' END AS observed_revision,
                (CASE WHEN s.payload#>>'{row,display,posted_odds}' IS NOT NULL
                    THEN o.book->>'received_at'
                    ELSE s.payload#>>'{dashboard_last_known,saved_price,as_of}'
                 END)::timestamptz AS received_at,
                CASE WHEN s.payload#>>'{row,display,posted_odds}' IS NOT NULL THEN o.book->>'valid_until'
                     ELSE s.payload#>>'{dashboard_last_known,saved_price,valid_until}' END AS valid_until,
                o.book AS book,
                o.active,COALESCE(o.book->>'reason',s.payload->>'reference_reason') AS reason
            FROM public.native_trading_book_summary b
            JOIN public.native_trading_offer o ON o.id=b.offer_id
            JOIN public.native_trading_snapshot s ON s.id=o.snapshot_id
            WHERE (b.sgo_event_id,b.sgo_start)=(game.event_id,game.starts_at)
                AND o.game_link->>'status'='matched' AND o.published_at<=%s
                AND COALESCE(s.payload#>>'{row,display,posted_odds}',
                             s.payload#>>'{dashboard_last_known,saved_price,odds}') IS NOT NULL
            ORDER BY received_at DESC NULLS LAST,o.published_at DESC,o.id
            LIMIT 1
        ) head
    """, (list(events), list(starts), at)).fetchall()
    observations = {}
    for row in rows:
        book = row.pop('book')
        row['request_started_at'], row['http_status'] = (
            receipt_facts(book) if book.get('received_at') and row['received_at'] == stamp(book['received_at'])
            else (None, None))
        row['received_at'] = row['received_at'].isoformat() if row['received_at'] else None
        row['offer_published_at'] = row['offer_published_at'].isoformat()
        row['confirmation_until'] = row['valid_until']
        untils = [stamp(book['lifecycle_valid_until'])] if book.get('lifecycle_valid_until') else []
        if execution_until := dashboard_execution_until(book):
            untils.append(execution_until)
        if not row.pop('active'):
            row['confirmation_state'] = 'withdrawn'
        elif untils and min(untils) <= at:
            row.update(confirmation_state='expired', reason='native_book_confirmation_expired')
        else:
            row['confirmation_state'] = 'unavailable' if book.get('reason') else 'current'
        key = row.pop('event_id'), row.pop('starts_at')
        observations[key] = row
    return observations


def record_attempts(db, attempts):
    """Retain the last three distinct Novig markets selected for each occurrence."""
    with db.transaction():
        for attempt in sorted(attempts, key=lambda item: (item.get('source_event_id') or '',
                                                          item['native_event_id'], item['market_id'])):
            selected = stamp(attempt['selected_at'])
            source_event_id, starts_at = attempt.get('source_event_id'), attempt.get('starts_at')
            if not source_event_id:
                match = db.execute("""
                    SELECT DISTINCT game_link->>'sgo_event_id' AS event_id,
                        game_link->>'sgo_start' AS starts_at
                    FROM public.native_trading_offer
                    WHERE venue='novig' AND native_event_id=%s AND starts_at=%s
                        AND game_link->>'status'='matched'
                    LIMIT 2
                """, (attempt['native_event_id'], starts_at)).fetchall()
                if len(match) != 1:
                    continue
                source_event_id, starts_at = match[0]['event_id'], match[0]['starts_at']
            _record_attempt(db, source_event_id, starts_at, selected, attempt)


def _record_attempt(db, event_id, starts_at, selected, attempt):
    started, response, valid = (stamp(attempt[key]) if attempt.get(key) else None
                                for key in ('started_at', 'response_at', 'valid_until'))
    status = attempt.get('http_status')
    reason = attempt.get('reason')
    market = attempt['market_id']
    fact = [market, selected.isoformat(), started.isoformat() if started else None,
            response.isoformat() if response else None, status,
            valid.isoformat() if valid else None, reason]
    db.execute(f"""
        INSERT INTO public.paper_t10_trail AS trail ({KEY},venue,request_market_id,request_selected_at,
            request_started_at,response_at,http_status,valid_until,not_started_reason,book_attempts)
        SELECT {KEY},'novig',%(market)s,%(selected)s,%(started)s,%(response)s,%(status)s,%(valid)s,
            %(not_started)s,%(fact)s FROM ({OCCURRENCES}) scope
        WHERE scope.source_starts_at=%(starts)s
        ON CONFLICT ({KEY}) DO UPDATE SET
            book_attempts=(SELECT jsonb_agg(fact ORDER BY (fact->>1)::timestamptz DESC,fact->>0)
                FROM (SELECT * FROM (
                    SELECT DISTINCT ON (fact->>0) fact
                    FROM jsonb_array_elements(trail.book_attempts || excluded.book_attempts) fact
                    ORDER BY fact->>0,(fact->>1)::timestamptz DESC,
                        ((fact->>3 IS NOT NULL) OR (fact->>6 IS NOT NULL)) DESC,
                        (fact->>2 IS NOT NULL) DESC
                ) latest ORDER BY (fact->>1)::timestamptz DESC,fact->>0 LIMIT 3) bounded),
            venue=COALESCE(trail.venue,excluded.venue),
            request_market_id=CASE WHEN trail.request_selected_at IS NULL
                OR excluded.request_selected_at>=trail.request_selected_at THEN excluded.request_market_id
                ELSE trail.request_market_id END,
            request_selected_at=GREATEST(trail.request_selected_at,excluded.request_selected_at),
            request_started_at=CASE WHEN trail.decision_committed_at IS NULL AND trail.offer_revision IS NULL
                THEN COALESCE(trail.request_started_at,excluded.request_started_at) ELSE trail.request_started_at END,
            response_at=CASE WHEN trail.decision_committed_at IS NULL AND trail.offer_revision IS NULL
                THEN COALESCE(trail.response_at,excluded.response_at) ELSE trail.response_at END,
            http_status=CASE WHEN trail.decision_committed_at IS NULL AND trail.offer_revision IS NULL
                THEN COALESCE(trail.http_status,excluded.http_status) ELSE trail.http_status END,
            valid_until=CASE WHEN trail.decision_committed_at IS NULL AND trail.offer_revision IS NULL
                THEN COALESCE(trail.valid_until,excluded.valid_until) ELSE trail.valid_until END,
            not_started_reason=CASE WHEN trail.request_selected_at IS NULL
                OR excluded.request_selected_at>trail.request_selected_at THEN excluded.not_started_reason
                WHEN excluded.request_selected_at=trail.request_selected_at
                THEN COALESCE(excluded.not_started_reason,trail.not_started_reason)
                ELSE trail.not_started_reason END
        WHERE trail.decision_committed_at IS NULL OR trail.decision_read_at>=excluded.request_selected_at
    """, dict(_scope({event_id}, selected), starts=stamp(starts_at), market=market, selected=selected,
              started=started, response=response, status=status, valid=valid,
              not_started=reason if not started else None, fact=Jsonb([fact])))


def record_window_evidence(db, row, assessment, reasons, *, clocks, current_production=None):
    """Keep the first and latest material assessments in one occurrence row."""
    timings = [clocks[name].isoformat() if name in clocks else None for name in ASSESSMENT_CLOCKS]
    evidence = dict(checked_at=clocks['assessed_at'].isoformat(), clocks=timings,
                    assessment=assessment, reasons=reasons)
    if 'matched' not in assessment:
        field = 'latest_read_failure' if assessment['state'] == 'read_failed' else 'latest_disposition'
        if field == 'latest_disposition':
            evidence.pop('clocks')
        else:
            evidence['clocks'] = [None, None, None, *timings[-2:]]
        db.execute(f'''
            INSERT INTO public.paper_t10_trail AS trail ({KEY},window_evidence)
            VALUES (%(campaign_id)s,%(game_id)s,%(schedule_id)s,%(target_at)s,
                    jsonb_build_object(%(field)s::text,%(evidence)s))
            ON CONFLICT ({KEY}) DO UPDATE SET window_evidence=
                COALESCE(trail.window_evidence,'{{}}'::jsonb) || excluded.window_evidence
            WHERE trail.decision_committed_at IS NULL
                AND trail.window_evidence->%(field)s->'reasons' IS DISTINCT FROM %(evidence)s->'reasons'
        ''', dict(row, field=field, evidence=Jsonb(evidence)))
        return
    # The first slot keeps exact representative offer/selection witnesses and
    # exclusion counts. The latest slot also keeps one revision per reason.
    first = dict(assessment)
    # The latest check can be expired after a usable committed quote passed
    # through the window. Retain one independent first-current witness.
    if current_production and current_production['count']:
        evidence['first_current_production'] = current_production
    if selected := first.get('selected'):
        first['selected'] = {key: selected[key] for key in ('revision', 'authority')}
    evidence['first_assessment'] = dict(evidence, assessment=first,
                                        reasons={reason: fact['count'] for reason, fact in reasons.items()})
    db.execute(f'''
        INSERT INTO public.paper_t10_trail AS trail ({KEY},window_evidence)
        VALUES (%(campaign_id)s,%(game_id)s,%(schedule_id)s,%(target_at)s,%(evidence)s)
        ON CONFLICT ({KEY}) DO UPDATE SET window_evidence=COALESCE(trail.window_evidence,'{{}}'::jsonb)
            || (excluded.window_evidence - 'first_assessment' - 'first_current_production')
            || CASE WHEN trail.window_evidence->'first_current_production' IS NULL
                AND excluded.window_evidence ? 'first_current_production'
                THEN jsonb_build_object('first_current_production',excluded.window_evidence->'first_current_production')
                ELSE '{{}}'::jsonb END
            || CASE WHEN NOT COALESCE(trail.window_evidence ? 'assessment',false)
                THEN jsonb_build_object('first_assessment',excluded.window_evidence->'first_assessment')
                ELSE '{{}}'::jsonb END
        WHERE trail.decision_committed_at IS NULL
            AND (trail.window_evidence->'assessment',trail.window_evidence->'reasons')
                IS DISTINCT FROM (excluded.window_evidence->'assessment',excluded.window_evidence->'reasons')
    ''', dict(row, evidence=Jsonb(evidence)))


def assessment_clocks(clocks):
    if clocks is None or isinstance(clocks, dict):
        return clocks
    return {name: value for name, value in zip(ASSESSMENT_CLOCKS, clocks, strict=True) if value is not None}


def window_evidence(db, row):
    return db.execute('''SELECT window_evidence FROM public.paper_t10_trail
        WHERE (campaign_id,game_id,schedule_id,target_at)=(%(campaign_id)s,%(game_id)s,%(schedule_id)s,%(target_at)s)
    ''', row).fetchone()


def record_decision(db, row, *, decided_at, at, state, reason, observation):
    observation = observation or {}
    db.execute(f"""
        WITH prior_sportsbook AS (
            -- A game discovered by the decision worker can have received a
            -- working page before its campaign/schedule key existed.
            SELECT to_timestamp(frame.received_order) AS received_at,d.admitted_at
            FROM public.sgo_event_evidence frame
            LEFT JOIN public.delivery_clock d ON d.provider='sportsgameodds'
                AND d.league=%(league)s AND d.received_at=to_timestamp(frame.received_order)
            WHERE frame.kind='frame' AND frame.event_id=%(source_event_id)s
                AND (frame.facts->>'starts_at')::timestamptz=%(starts_at)s
                AND to_timestamp(frame.received_order)<=%(read)s AND d.admitted_at<=%(read)s
                AND NOT EXISTS (SELECT 1 FROM public.paper_t10_trail t
                    WHERE (t.campaign_id,t.game_id,t.schedule_id,t.target_at)=
                          (%(campaign_id)s,%(game_id)s,%(schedule_id)s,%(target_at)s)
                      AND t.sportsbook_written_at IS NOT NULL)
        )
        INSERT INTO public.paper_t10_trail AS trail ({KEY},venue,market_id,request_started_at,response_at,
            http_status,valid_until,match_status,offer_revision,offer_committed_at,decision_read_at,
            decision_committed_at,posted_odds,confirmation_state,skip_reason,missing_stage,
            sportsbook_received_at,sportsbook_written_at,working_disposition)
        SELECT %(campaign_id)s,%(game_id)s,%(schedule_id)s,%(target_at)s,
            %(venue)s,%(market_id)s,%(start)s,%(response)s,%(http_status)s,%(valid)s,
            %(match)s,%(revision)s,%(published)s,%(read)s,%(decided)s,%(price)s,%(confirmation)s,
            %(reason)s, CASE WHEN %(stage)s='sportsbook_working_admission' AND p.admitted_at IS NOT NULL
                THEN 'venue_request' ELSE %(stage)s END,
            p.received_at,p.admitted_at,CASE WHEN p.admitted_at IS NOT NULL THEN 'working_admitted' END
        FROM (SELECT 1) decision LEFT JOIN prior_sportsbook p ON true
        ON CONFLICT ({KEY}) DO UPDATE SET
            sportsbook_received_at=COALESCE(trail.sportsbook_received_at,excluded.sportsbook_received_at),
            sportsbook_written_at=COALESCE(trail.sportsbook_written_at,excluded.sportsbook_written_at),
            working_disposition=COALESCE(trail.working_disposition,excluded.working_disposition),
            venue=COALESCE(excluded.venue,trail.venue),market_id=COALESCE(excluded.market_id,trail.market_id),
            response_at=COALESCE(excluded.response_at,trail.response_at),
            request_started_at=COALESCE(excluded.request_started_at,
                CASE WHEN excluded.market_id IS NULL OR
                    (trail.market_id,trail.response_at)=(excluded.market_id,excluded.response_at)
                    THEN trail.request_started_at END),
            http_status=COALESCE(excluded.http_status,
                CASE WHEN excluded.market_id IS NULL OR
                    (trail.market_id,trail.response_at)=(excluded.market_id,excluded.response_at)
                    THEN trail.http_status END),
            valid_until=COALESCE(excluded.valid_until,trail.valid_until),
            match_status=COALESCE(excluded.match_status,trail.match_status),
            offer_revision=COALESCE(excluded.offer_revision,trail.offer_revision),
            offer_committed_at=CASE WHEN excluded.offer_revision IS NULL OR trail.offer_revision=excluded.offer_revision
                THEN COALESCE(trail.offer_committed_at,excluded.offer_committed_at)
                ELSE excluded.offer_committed_at END,
            decision_read_at=excluded.decision_read_at,decision_committed_at=excluded.decision_committed_at,
            posted_odds=excluded.posted_odds,confirmation_state=excluded.confirmation_state,
            skip_reason=excluded.skip_reason,
            missing_stage=CASE
                WHEN %(state)s IN ('trade','pass','deadline_miss') OR excluded.missing_stage='decision_read'
                    OR excluded.offer_revision IS NOT NULL
                    THEN excluded.missing_stage
                WHEN COALESCE(trail.sportsbook_written_at,excluded.sportsbook_written_at) IS NULL
                    THEN 'sportsbook_working_admission'
                WHEN trail.match_status IS NOT NULL THEN 'priced_working_offer'
                WHEN EXISTS (SELECT 1 FROM jsonb_array_elements(trail.book_attempts) attempt
                    WHERE attempt->>5 IS NOT NULL) THEN 'exact_match'
                WHEN EXISTS (SELECT 1 FROM jsonb_array_elements(trail.book_attempts) attempt
                    WHERE attempt->>4='200') THEN 'venue_confirmation'
                WHEN trail.request_started_at IS NOT NULL THEN 'venue_response'
                WHEN trail.not_started_reason IS NOT NULL THEN 'venue_request_not_started'
                ELSE 'venue_request' END
    """, dict(row, read=at, decided=decided_at, state=state, reason=reason, venue=observation.get('venue'),
              market_id=observation.get('market_id'), start=observation.get('request_started_at'),
              response=observation.get('received_at'), http_status=observation.get('http_status'),
              valid=observation.get('valid_until'), match='matched' if observation else None,
              revision=observation.get('revision'), published=observation.get('offer_published_at'),
              price=observation.get('posted_odds'), confirmation=observation.get('confirmation_state'),
              stage=_missing_stage(state, reason, observation)))


def _missing_stage(state, reason, observation):
    if state in ('trade','pass'):
        return None
    if state == 'deadline_miss' or reason in ('dashboard_evidence_read_timeout',
            'dashboard_evidence_read_cancelled', 'dashboard_evidence_malformed'):
        return 'decision_read'
    if not observation:
        return 'sportsbook_working_admission'
    if observation['confirmation_state'] != 'current':
        return 'venue_confirmation'
    return 'reference_or_sizing'
