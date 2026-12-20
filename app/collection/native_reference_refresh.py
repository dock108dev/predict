"""Paced working reference refreshes for the admitted SGO slate."""

from datetime import timedelta
from math import ceil

from app.storage.native_trading import PRIORITY_WINDOW
from app.storage.paper_t10_trail import LEAD
from app.storage.store import stamp
from .activity_collector import ActivityBudgetDelayed, admit_dispatch, bounded_failure_reason
from .current_policy import PregameWindowClosed, aggregate_scope
from .experiment_acquisition import REQUEST_RESERVATION_SECONDS, late_protection_until
from .sportsgameodds_adapter import exact_event_retrieval
from .sportsgameodds_collector import AccountAdmissionDelayed
from .sportsgameodds_current_rows import linked_event_ids
from .sportsgameodds_schedule import response_object_charge

REQUEST_SPACING = timedelta(seconds=15)
DISTANT_EVENT_BATCH = 3
# Eligibility is per event. The daily working allocation paces dispatch.
REFRESH_PERIOD = timedelta(minutes=15)


class NativeReferenceRefresh:
    def __init__(self, worker):
        self.worker = worker
        self.attempted = {}
        self.next_scan = None
        self.due_at = None
        self.next_due_at = None

    def plan(self, at, horizon, *, object_limit=DISTANT_EVENT_BATCH, manual=None):
        worker = self.worker
        until = at + timedelta(seconds=horizon) if horizon is not None else None
        leagues = aggregate_scope(worker.service.config)
        self.attempted = {
            eid: when
            for eid, when in self.attempted.items()
            if at - when < REFRESH_PERIOD
        }
        due_events, deadlines = [], []
        approach = at + LEAD + timedelta(seconds=2 * REQUEST_RESERVATION_SECONDS)
        for eid, event in worker.events.items():
            if manual and manual['event_id'] not in (None, eid):
                continue
            starts = stamp(event["starts_at"])
            if (event['league'] not in leagues or starts <= at or (until is not None and starts > until)
                    or not worker.event_in_scope(event, at)):
                continue
            receipt = stamp(event["received_at"])
            last_polled = stamp(event.get("last_polled_at", event["received_at"]))
            due = max(receipt, last_polled, self.attempted.get(eid, receipt)) + REFRESH_PERIOD
            if due < starts:
                deadlines.append(due)
            if manual or due <= at:
                # Prioritize only already-due requests for a linked Novig
                # occurrence approaching T−10. The protected capture, request
                # spacing and object budget still govern dispatch.
                novig_priority = starts <= approach and bool(
                    linked_event_ids(event.get("bookmaker_event_links") or {}).get("novig_event")
                )
                due_events.append((not novig_priority, starts if novig_priority else due,
                                   due, eid, starts <= at + PRIORITY_WINDOW))
        due_events.sort()
        self.due_at = due_events[0][2] if due_events else None
        self.next_due_at = min(deadlines, default=None)
        if not due_events:
            return [], False
        if due_events[0][-1]:
            return [due_events[0][-2]], True
        # Batch only consecutive oldest main-line requests. An alternate-line
        # request retains its turn and never changes which event is due first.
        event_ids = []
        for *_, eid, include_alternates in due_events[:object_limit]:
            if include_alternates:
                break
            event_ids.append(eid)
        return event_ids, False

    def skip(self, reason, timing, *, update_status=True):
        metrics = self.worker.metrics
        counts = metrics.setdefault('working_skipped_turns', {})
        counts[reason] = counts.get(reason, 0) + 1
        metrics['last_working_skip'] = dict(reason=reason, **timing)
        if update_status:
            metrics['dashboard_reference_refresh'] = dict(state='skipped', reason=reason, **timing)

    @staticmethod
    def spacing(plan, objects):
        if plan is None:
            return REQUEST_SPACING
        daily = plan['working_objects_per_day']
        if not daily:
            return timedelta(minutes=1)
        return max(REQUEST_SPACING, timedelta(seconds=ceil(objects * 86400 / daily)))

    async def __call__(self, status):
        """Refresh the oldest due games within existing acquisition headroom."""
        worker = self.worker
        at = worker.now()
        controls = worker.controls()
        request = worker.metrics.get('manual_reference_refresh') or {}
        manual = request if request.get('state') == 'queued' else None
        if controls['stopped'] or controls['source_paused']:
            return False
        if not manual and self.next_scan and at < self.next_scan:
            return False
        plan = status.get('ordinary_poll_plan')
        maximum = min(DISTANT_EVENT_BATCH, max(1, plan['available'])) if plan is not None else DISTANT_EVENT_BATCH
        horizon = status['settings']['monitor_horizon_seconds']
        if manual and (worker.experiment_late_waiting or late_protection_until(worker, at=at)):
            worker.metrics['manual_reference_refresh'] = dict(manual, reason='protected_tminus10_capture_due')
            return False
        previous_scan = self.next_scan
        mode = {'manual': manual} if manual else {}
        event_ids, include_alternates = self.plan(at, horizon, object_limit=maximum, **mode)
        self.next_scan = at + self.spacing(plan, 1)
        try:
            if not event_ids:
                if manual:
                    worker.metrics['manual_reference_refresh'] = dict(manual, state='failed',
                        reason='sgo_manual_event_outside_active_slate' if manual['event_id'] else 'no_active_pregame_events',
                        completed_at=at.isoformat(), requested_events=0, returned_events=0)
                else:
                    self.skip('no_due_active_events', dict(attempted_at=at.isoformat()), update_status=False)
                return False
            return await self._refresh_turn(event_ids, include_alternates, plan, at, manual=manual)
        finally:
            if manual and previous_scan and previous_scan > at:
                current = worker.metrics['manual_reference_refresh']
                if current.get('receipt_sha256'):
                    # Debit a manual request against the still-unspent part of
                    # the ordinary schedule it bypassed.
                    self.next_scan += previous_scan - at
                else:
                    self.next_scan = max(self.next_scan, previous_scan)
            if event_ids or manual:
                # Considered events have advanced their attempt clock. The
                # completed turn retains its own deadline in its evidence.
                self.plan(worker.now(), horizon, object_limit=maximum)
            if (lane := worker.metrics.get('quote_lane')) is not None:
                due = self.next_due_at
                lane['next_working_due_at'] = due.isoformat() if due else None
                lane['next_working_check_at'] = max(due, self.next_scan).isoformat() if due else None

    async def _refresh_turn(self, event_ids, include_alternates, plan, at, *, manual=None):
        from app.diagnostics import failure
        from psycopg import Error as DatabaseError

        worker = self.worker
        timing = dict(due_at=self.due_at.isoformat(), attempted_at=at.isoformat(),
                      overdue=at > self.due_at)

        def skip(reason):
            if not manual:
                self.skip(reason, timing)
            elif reason == 'protected_tminus10_capture_due':
                worker.metrics['manual_reference_refresh'] = dict(manual, state='queued', reason=reason)
            elif (pending := getattr(worker, 'pending_publication', None)) and (
                    pending.get('manual_reference_refresh') or {}).get('id') == manual['id']:
                worker.metrics['manual_reference_refresh'] = dict(manual, state='running', reason=reason,
                    pull_id=pending['pull_id'], receipt_sha256=pending['receipt_sha256'],
                    received_at=pending['received_at'])
            else:
                worker.metrics['manual_reference_refresh'] = dict(manual, state='failed', reason=reason,
                    completed_at=worker.now().isoformat())

        if manual:
            manual = dict(manual, requested_event_ids=event_ids, requested_events=len(event_ids))
        if worker.experiment_late_waiting or late_protection_until(worker, at=at):
            skip('protected_tminus10_capture_due')
            return False
        if plan is not None and (not plan['available'] or not plan['working_objects_per_day']):
            skip(plan['reason'] or 'sgo_ordinary_checkpoint_allocation')
            return False
        # A considered batch relinquishes its turn even when admission refuses
        # it. Rotate past failures without changing any source clock.
        self.attempted.update(dict.fromkeys(event_ids, at))
        try:
            admit_dispatch(worker, len(event_ids))
        except ActivityBudgetDelayed as exc:
            skip(str(exc))
            return False

        params = worker.params(event_ids=event_ids, include_alternates=include_alternates)
        if manual:
            manual = dict(manual, state='running', reason=None, started_at=at.isoformat())
            worker.metrics['manual_reference_refresh'] = manual
        else:
            worker.metrics['dashboard_reference_refresh'] = dict(state='in_flight', **timing)
        try:
            page = await worker._fetch(params, **({'manual_request_id':manual['id']} if manual else {}))
        except (ActivityBudgetDelayed, AccountAdmissionDelayed) as exc:
            skip(exc.reason_code if isinstance(exc, AccountAdmissionDelayed) else str(exc))
            if interrupted := getattr(worker, 'record_reference_interruption', None):
                await interrupted(exc)
            return False
        except PregameWindowClosed:
            skip('pregame_window_closed')
            return False
        except (RuntimeError, ValueError, DatabaseError) as exc:
            failure(__name__, "native_reference_refresh", exc)
            skip(bounded_failure_reason(exc))
            if interrupted := getattr(worker, 'record_reference_interruption', None):
                await interrupted(exc)
            self.next_scan = at + self.spacing(plan, len(event_ids))
        else:
            charged = response_object_charge(len(page.events))
            self.next_scan = at + self.spacing(plan, charged)
            if manual:
                source = next((entry for entry in reversed(worker.metrics.get('recent_page_clocks', ()))
                               if entry['pull_id'] == page.pull_id and entry['attempt_id'] == page.attempt_id), {})
                worker._complete_manual_reference_refresh(manual,
                    dict(source, pull_id=page.pull_id, receipt_sha256=page.receipt_sha256),
                    received_at=page.received_at, returned=[event['event_id'] for event in page.events])
                return True
            retrieval = exact_event_retrieval(set(event_ids), page.events, page.next_cursor)
            worker.metrics["dashboard_reference_refresh"] = dict(
                state="ready" if retrieval['state'] == 'all_requested_members_returned' else "partial",
                next_cursor_present=retrieval['next_cursor_present'],
                received_at=page.received_at,
                receipt_sha256=getattr(page, 'receipt_sha256', None),
                http_seconds=getattr(page, 'http_seconds', None),
                requested_events=len(event_ids),
                returned_events=len(page.events),
                charged_objects=charged,
                reference_rows=len(page.quotes),
                **timing,
            )
        finally:
            # A slow exact request must still leave turns for daily discovery.
            # The two lanes share one serial provider worker.
            self.next_scan = max(self.next_scan, worker.now() + REQUEST_SPACING)
        return True
