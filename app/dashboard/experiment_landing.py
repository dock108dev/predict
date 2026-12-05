"""Prepare a shared, read-only landing result from campaign publications."""

from collections import Counter
from datetime import date, datetime, time, timedelta

from app.research import paper_campaigns as campaigns, paper_depth, paper_results
from app.research.paper_first_decisions import VISIBLE_BUDGET
from app.storage.store import stamp


def _saved_day(db, head, variant, *, native_depth, legacy_depth):
    run = db.execute('''SELECT recorded_at,payload->'report' AS report
        FROM public.research_workspace_run WHERE id=%s''', (head['run_id'],)).fetchone()
    source = run['report']
    games = source['games']
    tickets = source['portfolios'][variant]['tickets']
    selected = {ticket['game_id'] for ticket in tickets}
    coverage, reasons = Counter(), Counter()
    usable = blocked = 0
    for game in games:
        evaluable = game['status'] in paper_results.CAPTURED and (
            not native_depth or paper_depth.usable_official_depth(game)) and (
            not legacy_depth or bool(game.get('depth_receipt_id')))
        usable += evaluable
        detail = game.get('coverage') or {}
        state, reason = campaigns._ledger_capture(
            dict(game, starts_at=game.get('starts_at'), reason=game.get('reason'),
                 native_depth_status=game.get('native_depth_status'), depth_receipt_id=game.get('depth_receipt_id'),
                 incomplete=detail.get('incomplete'), coverage_reason=detail.get('reason')),
            native_depth=native_depth, legacy_depth=legacy_depth, selected=game['game_id'] in selected,
            now=run['recorded_at'])
        coverage[state] += 1
        if not evaluable and state in ('partial', 'refused', 'missing'):
            blocked += 1
            if reason:
                reasons[reason] += 1
    publication = None
    if head['current_result_id']:
        publication = db.execute('''SELECT processed_at,payload#>ARRAY['portfolios',%s,'tickets'] AS tickets
            FROM public.paper_result_report WHERE run_id=%s AND id=%s''',
            (variant, head['run_id'], head['current_result_id'])).fetchone()
    grades = {ticket['id']: ticket for ticket in publication['tickets']} if publication else {}
    ledger = [campaigns._ledger_grade(ticket, grades.get(ticket['id'])) for ticket in tickets]
    summary = paper_results._summary(ledger)
    eligible = len(games) - coverage['cancelled'] - coverage['excluded']
    return dict(run_id=head['run_id'], saved_at=run['recorded_at'].isoformat(),
                graded_at=publication['processed_at'].isoformat() if publication else None,
                tracked=eligible, usable=usable, blocked=blocked, pending=coverage['pending'],
                reasons=dict(reasons), summary=summary), ledger


def _live_decisions(db, identity, start, end, recent):
    # The campaign and target-time index limits both reads to one reporting
    # period. The grouped counts are complete. Only recent detail is sampled.
    counts = db.execute('''SELECT ((target_at+interval '10 minutes') AT TIME ZONE 'America/New_York')::date AS day,
            state,reason,count(*) AS total,
            sum(CASE WHEN state='trade' THEN jsonb_array_length(payload->'tickets') ELSE 0 END) AS tickets
        FROM public.paper_first_decision WHERE campaign_id=%s AND target_at>=%s AND target_at<%s
        GROUP BY 1,2,3''', (identity, start, end)).fetchall()
    rows = db.execute('''SELECT game_id,schedule_id,target_at,deadline_at,decided_at,state,reason,payload,
            source_commit_at,official_recorded_at,quote_expires_at,
            payload->>'title' AS title,payload->>'league' AS league
        FROM public.paper_first_decision WHERE campaign_id=%s AND target_at>=%s AND target_at<%s
        ORDER BY decided_at DESC,target_at DESC,game_id,schedule_id LIMIT 24''', (identity, max(start, recent), end)).fetchall()
    preview = [dict({key: value.isoformat() if isinstance(value, datetime) else value for key, value in row.items()},
                    decision_deadline_at=(row['deadline_at'] + VISIBLE_BUDGET).isoformat()) for row in rows]
    return counts, preview


def _cutoff(day):
    return datetime.combine(day, time.min, campaigns.EASTERN) - timedelta(minutes=10)


def _iso(value):
    return value.isoformat() if value else None


def _top_reasons(counts):
    # Match the persisted JSON shape and keep tied reasons in a stable order.
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [[reason, total] for reason, total in ranked[:3]]


class ExperimentLanding:
    """Keep immutable summary projections keyed by the committed run and grade IDs."""

    def __init__(self):
        self._saved = {}
        self._summary = paper_results._summary([])

    def build(self, connector):
        with connector() as db, db.transaction():
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            db.execute("SET LOCAL statement_timeout='3s'")
            db.execute("SET LOCAL lock_timeout='300ms'")
            return self._read(db)

    def _read(self, db):
        now = campaigns.queue.utc()
        eastern_today = now.astimezone(campaigns.EASTERN).date()
        value = campaigns.discovery(db)
        active = next((item for item in value['campaigns'] if not campaigns._retired(item, now)), None)
        if active is None:
            self._saved = {}
            self._summary = paper_results._summary([])
            return dict(value, result=None)
        identity = active['id']
        start = date.fromisoformat(active.get('reporting_start_date') or active['start_date'])
        end = min(eastern_today, date.fromisoformat(active['end_date']))
        native_depth = active.get('depth_policy') == paper_depth.NATIVE_CAMPAIGN_POLICY
        legacy_depth = active.get('depth_policy') in (paper_depth.VERSION, paper_depth.ALL_SPORTS_VERSION)
        mode = campaigns.modes(active)[0]
        variant = active['portfolios'][0]
        counts, preview = ([], [])
        epoch = None
        if native_depth and active.get('prospective_start_at'):
            row = db.execute('SELECT active_at FROM public.paper_first_decision_epoch WHERE singleton').fetchone()
            epoch = max(_cutoff(start), stamp(active['prospective_start_at']), row['active_at'])
            counts, preview = _live_decisions(db, identity, epoch, _cutoff(end + timedelta(days=1)),
                                             _cutoff(eastern_today - timedelta(days=1)))
        decisions, live_tickets, reasons = {}, Counter(), Counter()
        for entry in counts:
            decisions.setdefault(entry['day'], Counter())[entry['state']] += entry['total']
            live_tickets[entry['day']] += entry['tickets'] or 0
            if entry['state'] not in ('trade', 'pass'):
                reasons[entry['reason']] += entry['total']

        heads = db.execute('''SELECT d.game_date,d.run_id,d.state,d.lease_until,d.last_error,d.updated_at,
                j.current_result_id,j.last_error AS grading_error,j.generation,j.processed_generation
            FROM public.paper_campaign_day d LEFT JOIN public.paper_result_job j ON j.run_id=d.run_id
            WHERE d.campaign_id=%s AND d.game_date BETWEEN %s AND %s ORDER BY d.game_date DESC''',
            (identity, start, end)).fetchall()
        saved, days, coverage, saved_reasons = {}, [], Counter(), Counter()
        first_target = active.get('retained_replay_start_at') or active.get('prospective_start_at')
        first_day = campaigns._target_day(first_target) if first_target else start
        for head in heads:
            day = head['game_date']
            state = ('replaying' if head['lease_until'] and head['lease_until'] > now else head['state'])
            if not head['run_id']:
                if day < first_day:
                    state = 'before_first_decision'
                elif state == 'scheduled':
                    state = 'replay_queued'
            publication = None
            if head['run_id']:
                key = (head['run_id'], head['current_result_id'], variant)
                if key not in self._saved:
                    saved[key] = _saved_day(db, head, variant, native_depth=native_depth, legacy_depth=legacy_depth)
                else:
                    saved[key] = self._saved[key]
                publication, _ = saved[key]
                saved_reasons.update(publication['reasons'])
                coverage.update({name: publication[name] for name in ('tracked', 'usable', 'blocked', 'pending')})
            days.append(dict(date=day.isoformat(), state=state, replay_error=campaigns.replay_failure(head['last_error']),
                             checked_at=_iso(head['updated_at']), saved=publication,
                             grading_error=bool(head['grading_error']),
                             grading_pending=head['generation'] != head['processed_generation'],
                             decisions=dict(decisions.get(day, {})), live_tickets=live_tickets[day]))
        if saved.keys() != self._saved.keys():
            self._summary = paper_results._summary([ticket for _, tickets in saved.values() for ticket in tickets])
        self._saved = saved
        totals = Counter()
        for states in decisions.values():
            totals.update(states)
        result = dict(campaign_id=identity, mode=mode, variant=variant, start=start.isoformat(), end=end.isoformat(),
                      days=days, saved_summary=self._summary, saved_days=len(saved),
                      coverage=dict(coverage), saved_reasons=_top_reasons(saved_reasons),
                      live=dict(since=_iso(epoch), counts=dict(totals), tickets=live_tickets.total(),
                                reasons=_top_reasons(reasons), preview=preview))
        return dict(value, result=result)
