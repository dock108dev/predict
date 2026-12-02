"""Paced reference refreshes for exact upcoming Dashboard games."""

from datetime import timedelta

from app.storage.native_trading import HORIZON, PRIORITY_WINDOW, REFERENCE_AGE
from app.storage.store import connect, stamp
from .activity_collector import ActivityBudgetDelayed, admit_dispatch, bounded_failure_reason
from .bulk_checkpoint import owned_thread
from .current_policy import PregameWindowClosed
from .experiment_acquisition import late_protection_until
from .sportsgameodds_collector import AccountAdmissionDelayed

REQUEST_SPACING = timedelta(seconds=15)
DISTANT_EVENT_BATCH = 3
# Leave one third of the source-age window for provider quote lag, queueing,
# and checkpoints on the shared request lane.
REFRESH_MARGIN = REFERENCE_AGE / 3
REFRESH_PERIOD = REFERENCE_AGE - REFRESH_MARGIN


def targets(db, *, at, until):
    return db.execute(
        """WITH offers AS (
            SELECT game_link->>'sgo_event_id' event_id,starts_at,book_valid_until,
                reference_valid_until,line_role,
                book_valid_until>%(at)s
                  AND book->>'reason' IS NULL AND book->'levels'->0 IS NOT NULL
                  AND (book->>'received_at')::timestamptz<=%(at)s AS priced
            FROM public.native_trading_offer
            WHERE active AND starts_at>%(at)s AND starts_at<=%(until)s
              AND game_link->>'status'='matched'
        )
        SELECT event_id,min(starts_at) starts_at,max(book_valid_until) book_until,
        min(reference_valid_until) FILTER (
            WHERE priced AND reference_valid_until>%(recover_after)s
              AND (starts_at<=%(priority_until)s OR line_role='main')
        ) AS reference_until,
        bool_or(line_role='main' AND priced
            AND (reference_valid_until IS NULL OR reference_valid_until<=%(renew_by)s)
        ) AS priced_reference_due
        FROM offers GROUP BY event_id""",
        dict(at=at, until=until, priority_until=at + PRIORITY_WINDOW,
             recover_after=at - REFRESH_MARGIN, renew_by=at + REFRESH_MARGIN),
    ).fetchall()


class NativeReferenceRefresh:
    def __init__(self, worker, *, connector=connect):
        self.worker = worker
        self.connector = connector
        self.attempted = {}
        self.next_scan = None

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
            if target["reference_until"]:
                # A broad pull can advance the event receipt while leaving an
                # exact reference close to or just past expiry. Keep the retry
                # cap above. Missing and long-expired inputs use receipt pacing.
                due = min(due, target["reference_until"] - REFRESH_MARGIN)
            if due <= at:
                ranked.append(
                    (
                        distant,
                        not (target["book_until"] and target["book_until"] > at),
                        due,
                        target["starts_at"],
                        eid,
                    )
                )
        ranked.sort()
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
            if not event_ids:
                return False
            admit_dispatch(worker, status, len(event_ids))
        except ActivityBudgetDelayed as exc:
            self.next_scan = max(self.next_scan, exc.retry_at)
            worker.metrics["dashboard_reference_refresh"] = dict(
                state="deferred", reason=str(exc)
            )
            return False
        except DatabaseError as exc:
            failure(__name__, "native_reference_candidates", exc)
            return False

        params = worker.params(event_ids=event_ids, include_alternates=include_alternates)
        try:
            page = await worker._fetch(params)
        except (ActivityBudgetDelayed, AccountAdmissionDelayed) as exc:
            self.next_scan = max(self.next_scan, exc.retry_at or at + timedelta(minutes=1))
            worker.metrics["dashboard_reference_refresh"] = dict(
                state="deferred", reason=str(exc)
            )
            return False
        except PregameWindowClosed:
            return False
        except (RuntimeError, ValueError, DatabaseError) as exc:
            failure(__name__, "native_reference_refresh", exc)
            worker.metrics["dashboard_reference_refresh"] = dict(
                state="unavailable", reason=bounded_failure_reason(exc)
            )
        else:
            worker.metrics["dashboard_reference_refresh"] = dict(
                state="ready",
                received_at=page.received_at,
                requested_events=len(event_ids),
                returned_events=len(page.events),
                reference_rows=len(page.quotes),
            )
        finally:
            # A slow exact request must still leave turns for daily discovery.
            # The two lanes share one serial provider worker.
            self.next_scan = max(self.next_scan, worker.now() + REQUEST_SPACING)
        self.attempted.update(dict.fromkeys(event_ids, at))
        return True
