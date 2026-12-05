"""Paced working reference refreshes for the admitted SGO slate."""

from datetime import timedelta

from app.storage.native_trading import HORIZON, PRIORITY_WINDOW
from app.storage.store import stamp
from .activity_collector import ActivityBudgetDelayed, admit_dispatch, bounded_failure_reason
from .current_policy import PregameWindowClosed, aggregate_scope
from .experiment_acquisition import late_protection_until
from .sportsgameodds_adapter import exact_event_retrieval
from .sportsgameodds_collector import AccountAdmissionDelayed

REQUEST_SPACING = timedelta(seconds=15)
DISTANT_EVENT_BATCH = 3
# The cadence paces requests. An overdue check has no bearing on quote state.
REFRESH_PERIOD = timedelta(minutes=15)


class NativeReferenceRefresh:
    def __init__(self, worker):
        self.worker = worker
        self.attempted = {}
        self.next_scan = None
        self.due_at = None

    def plan(self, at, horizon):
        worker = self.worker
        until = at + (min(HORIZON, timedelta(seconds=horizon)) if horizon else HORIZON)
        leagues = aggregate_scope(worker.service.config)
        self.attempted = {
            eid: when
            for eid, when in self.attempted.items()
            if at - when < REFRESH_PERIOD
        }
        due_events = []
        for eid, event in worker.events.items():
            starts = stamp(event["starts_at"])
            if event["league"] not in leagues or not at < starts <= until or not worker.event_in_scope(event, at):
                continue
            receipt = stamp(event["received_at"])
            last_polled = stamp(event.get("last_polled_at", event["received_at"]))
            due = max(receipt, last_polled, self.attempted.get(eid, receipt)) + REFRESH_PERIOD
            if due <= at:
                due_events.append((due, eid, starts <= at + PRIORITY_WINDOW))
        due_events.sort()
        self.due_at = due_events[0][0] if due_events else None
        if not due_events:
            return [], False
        if due_events[0][2]:
            return [due_events[0][1]], True
        # Batch only consecutive oldest main-line requests. An alternate-line
        # request retains its turn and never changes which event is due first.
        event_ids = []
        for _, eid, include_alternates in due_events[:DISTANT_EVENT_BATCH]:
            if include_alternates:
                break
            event_ids.append(eid)
        return event_ids, False

    async def __call__(self, status):
        """Refresh the oldest due games within existing acquisition headroom."""
        worker = self.worker
        at = worker.now()
        controls = worker.controls()
        if (
            controls["stopped"]
            or controls["source_paused"]
            or (self.next_scan and at < self.next_scan)
        ):
            return False
        self.next_scan = at + REQUEST_SPACING
        if worker.experiment_late_waiting or late_protection_until(worker, at=at):
            return False
        from app.diagnostics import failure
        from psycopg import Error as DatabaseError

        event_ids, include_alternates = self.plan(at, status["settings"]["monitor_horizon_seconds"])
        if not event_ids:
            return False
        timing = dict(due_at=self.due_at.isoformat(), attempted_at=at.isoformat(),
                      overdue=at > self.due_at)
        try:
            admit_dispatch(worker, status, len(event_ids))
        except ActivityBudgetDelayed as exc:
            self.next_scan = max(self.next_scan, exc.retry_at)
            worker.metrics["dashboard_reference_refresh"] = dict(
                state="deferred", reason=str(exc), **timing
            )
            return False

        params = worker.params(event_ids=event_ids, include_alternates=include_alternates)
        worker.metrics["dashboard_reference_refresh"] = dict(state="in_flight", **timing)
        try:
            page = await worker._fetch(params)
        except (ActivityBudgetDelayed, AccountAdmissionDelayed) as exc:
            self.next_scan = max(self.next_scan, exc.retry_at or at + timedelta(minutes=1))
            worker.metrics["dashboard_reference_refresh"] = dict(
                state="deferred", reason=str(exc), **timing
            )
            return False
        except PregameWindowClosed:
            worker.metrics["dashboard_reference_refresh"] = dict(
                state="deferred", reason="pregame_window_closed", **timing)
            return False
        except (RuntimeError, ValueError, DatabaseError) as exc:
            failure(__name__, "native_reference_refresh", exc)
            worker.metrics["dashboard_reference_refresh"] = dict(
                state="unavailable", reason=bounded_failure_reason(exc), **timing
            )
        else:
            retrieval = exact_event_retrieval(set(event_ids), page.events, page.next_cursor)
            worker.metrics["dashboard_reference_refresh"] = dict(
                state="ready" if retrieval['state'] == 'all_requested_members_returned' else "partial",
                next_cursor_present=retrieval['next_cursor_present'],
                received_at=page.received_at,
                receipt_sha256=getattr(page, 'receipt_sha256', None),
                http_seconds=getattr(page, 'http_seconds', None),
                requested_events=len(event_ids),
                returned_events=len(page.events),
                reference_rows=len(page.quotes),
                **timing,
            )
        finally:
            # A slow exact request must still leave turns for daily discovery.
            # The two lanes share one serial provider worker.
            self.next_scan = max(self.next_scan, worker.now() + REQUEST_SPACING)
        self.attempted.update(dict.fromkeys(event_ids, at))
        return True
