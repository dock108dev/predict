"""Paced reference refreshes for exact upcoming Dashboard games."""

from datetime import timedelta

from app.storage.native_trading import HORIZON, PRIORITY_WINDOW
from app.storage.store import connect, stamp
from .activity_collector import ActivityBudgetDelayed, admit_dispatch, bounded_failure_reason
from .bulk_checkpoint import owned_thread
from .current_policy import PregameWindowClosed
from .experiment_acquisition import late_protection_until
from .sportsgameodds_collector import AccountAdmissionDelayed

REQUEST_SPACING = timedelta(seconds=15)
DISTANT_EVENT_BATCH = 3
# The cadence paces requests. An overdue check has no bearing on quote state.
REFRESH_PERIOD = timedelta(minutes=15)


def targets(db, *, at, until):
    return db.execute(
        """WITH offers AS (
            SELECT o.game_link->>'sgo_event_id' event_id,o.starts_at,o.line_role,
                checked.reference_checked_at,
                o.book->>'reason' IS NULL AND o.book->>'continuity_lost_at' IS NULL
                  AND o.book->'levels'->0 IS NOT NULL
                  AND (o.book->>'received_at')::timestamptz<=%(at)s AS priced
            FROM public.native_trading_offer o JOIN public.native_trading_snapshot s ON s.id=o.snapshot_id
            LEFT JOIN LATERAL (
                SELECT min(COALESCE(price->>'checked_at',price->>'received_at')::timestamptz) reference_checked_at
                FROM jsonb_array_elements(COALESCE(s.payload#>'{reference,required_input_prices}',
                    s.payload#>'{reference,prices}','[]'::jsonb)) AS price
            ) checked ON true
            WHERE o.active AND o.starts_at>%(at)s AND o.starts_at<=%(until)s
              AND o.game_link->>'status'='matched'
        )
        SELECT event_id,min(starts_at) starts_at,bool_or(priced) has_priced_book,
        min(reference_checked_at) FILTER (
            WHERE priced AND (starts_at<=%(priority_until)s OR line_role='main')
        ) AS reference_checked_at,
        bool_or(line_role='main' AND priced
            AND (reference_checked_at IS NULL OR reference_checked_at<=%(due_since)s)
        ) AS priced_reference_due
        FROM offers GROUP BY event_id""",
        dict(at=at, until=until, priority_until=at + PRIORITY_WINDOW,
             due_since=at - REFRESH_PERIOD),
    ).fetchall()


class NativeReferenceRefresh:
    def __init__(self, worker, *, connector=connect):
        self.worker = worker
        self.connector = connector
        self.attempted = {}
        self.next_scan = None
        self.due_at = None

    def plan(self, at, horizon):
        worker = self.worker
        until = at + (min(HORIZON, timedelta(seconds=horizon)) if horizon else HORIZON)
        with self.connector() as db:
            candidates = targets(db, at=at, until=until)
        self.attempted = {
            eid: when
            for eid, when in self.attempted.items()
            if at - when < REFRESH_PERIOD
        }
        ranked = []
        for target in candidates:
            eid = target["event_id"]
            event = worker.events.get(eid)
            if (
                eid in self.attempted
                or event is None
                or not worker.event_in_scope(event, at)
                or not at < stamp(event["starts_at"]) <= until
            ):
                continue
            distant = stamp(event["starts_at"]) > at + PRIORITY_WINDOW
            if distant and not target.get("priced_reference_due"):
                continue
            receipt = stamp(event.get("last_polled_at", event["received_at"]))
            due = receipt + REFRESH_PERIOD
            if checked := target["reference_checked_at"]:
                # A broad pull can update the game schedule while omitting a
                # contributing side. Pace that side from its own accepted check.
                due = min(due, checked + REFRESH_PERIOD)
            if due <= at:
                ranked.append(
                    (
                        distant,
                        not target["has_priced_book"],
                        due,
                        target["starts_at"],
                        eid,
                    )
                )
        ranked.sort()
        self.due_at = ranked[0][2] if ranked else None
        if not ranked:
            return [], False
        if not ranked[0][0]:
            return [ranked[0][-1]], True
        return [item[-1] for item in ranked[:DISTANT_EVENT_BATCH]], False

    async def __call__(self, status):
        """Refresh near-term alternates or a small batch of distant main lines."""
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

        try:
            event_ids, include_alternates = await owned_thread(
                self.plan, at, status["settings"]["monitor_horizon_seconds"]
            )
        except DatabaseError as exc:
            failure(__name__, "native_reference_candidates", exc)
            return False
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
            returned = {event['event_id'] for event in page.events}
            for event in page.events:
                returned.update(event.get('aliases', ()))
            complete = set(event_ids) <= returned and not getattr(page, 'next_cursor', None)
            worker.metrics["dashboard_reference_refresh"] = dict(
                state="ready" if complete else "partial",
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
