"""Paced working reference refreshes for the admitted SGO slate."""

from datetime import timedelta
from math import ceil

from app.storage.native_trading import PRIORITY_WINDOW
from app.storage.store import stamp
from .activity_collector import ActivityBudgetDelayed, OrdinaryStorageBusy, admit_dispatch, bounded_failure_reason
from .current_policy import DEFAULT, PregameWindowClosed, aggregate_scope
from .sportsgameodds_adapter import exact_event_retrieval
from .sportsgameodds_collector import AccountAdmissionDelayed, InvalidProviderPage
from .sportsgameodds_schedule import response_object_charge

REQUEST_SPACING = timedelta(seconds=15)
DISTANT_EVENT_BATCH = 3
MANUAL_EVENT_BATCH = 25
# Eligibility is per event. The daily working allocation paces dispatch.
REFRESH_PERIOD = timedelta(minutes=15)


class SgoTurnDeferred(ActivityBudgetDelayed):
    """The serial request slot was busy before transport."""


class NativeReferenceRefresh:
    def __init__(self, worker):
        self.worker = worker
        self.attempted = {}
        self.next_scan = None
        self.due_at = None
        self.next_due_at = None
        self.last_turn_duration = timedelta(0)

    def _manual_eligible(self, at, horizon):
        worker = self.worker
        until = at + timedelta(seconds=horizon) if horizon is not None else None
        leagues = aggregate_scope(worker.service.config)
        return sorted((stamp(event['starts_at']), event_id) for event_id,event in worker.events.items()
            if event['league'] in leagues and worker.event_in_scope(event, at)
            and (until is None or stamp(event['starts_at']) <= until) and not any(event.get('status', {}).get(key)
                for key in ('ended','completed','cancelled','delayed','suspended')))

    async def _manual_turn(self, status, at, request):
        from app.diagnostics import failure
        from psycopg import Error as DatabaseError

        worker = self.worker
        if worker.pending_publication:
            return False
        horizon = status['settings']['monitor_horizon_seconds']
        eligible = [event_id for _,event_id in self._manual_eligible(at, horizon)]
        if request['state'] == 'queued':
            worker.start_manual_reference_refresh(eligible, at)
        if (retry_at := request.get('retry_at')) and at < stamp(retry_at):
            request['reason'] = 'ordinary_storage_busy'
            return False
        request.pop('retry_at', None)
        scope = set(eligible)
        remaining = [eid for eid in worker.manual_reference_slate if eid in scope]
        if not remaining:
            reason = 'sgo_manual_event_outside_active_slate' if request['planned_events'] else 'no_active_pregame_events'
            worker.finish_manual_reference_refresh(reason)
            return False
        plan = status.get('ordinary_poll_plan')
        maximum = MANUAL_EVENT_BATCH if plan is None else min(MANUAL_EVENT_BATCH, plan['available'])
        if plan is not None and (maximum <= 0 or not plan['working_objects_per_day']):
            worker.finish_manual_reference_refresh(plan['reason'] or 'sgo_ordinary_daily_planning_limit')
            return False
        event_ids = remaining[:maximum]
        try:
            admit_dispatch(worker, len(event_ids))
        except ActivityBudgetDelayed as error:
            worker.finish_manual_reference_refresh(str(error))
            return False
        batch = dict(id=request['id'], requested_event_ids=event_ids)
        worker.manual_reference_batch = batch
        request['reason'] = None
        params = worker.params(event_ids=event_ids)
        charge = 0
        try:
            page = await worker._fetch(params, manual_request_id=request['id'])
        except (ActivityBudgetDelayed, AccountAdmissionDelayed, PregameWindowClosed,
                RuntimeError, ValueError, DatabaseError) as error:
            if isinstance(error, (ActivityBudgetDelayed, AccountAdmissionDelayed)):
                reason = error.reason_code if isinstance(error, AccountAdmissionDelayed) else str(error)
            elif isinstance(error, PregameWindowClosed):
                reason = 'pregame_window_closed'
            else:
                reason = bounded_failure_reason(error)
                failure(__name__, 'sgo_manual_reference_refresh', error)
            pending = worker.pending_publication or {}
            if isinstance(error, SgoTurnDeferred) and not batch.get('request_started_at') and not pending:
                # Keep the frozen slate intact. A reason string alone is not
                # evidence that no provider request was sent.
                worker.manual_reference_batch = None
                request['reason'] = reason
                return False
            retries = request.get('storage_retries', 0)
            retry_limit = worker.service.config.get('reconnect_failures', DEFAULT['reconnect_failures'])
            if (isinstance(error, OrdinaryStorageBusy) and not batch.get('request_started_at')
                    and not pending and retries < retry_limit):
                # Intake refused before transport and released any provisional
                # hold. Keep the unpaid members of the original frozen slate.
                worker.manual_reference_batch = None
                request.update(reason=reason, retry_at=error.retry_at.isoformat(), storage_retries=retries+1)
                return False
            if (pending.get('manual_reference_refresh') or {}).get('id') == request['id']:
                request['reason'] = reason
                charge = pending.get('charged_objects', len(event_ids))
            else:
                charge = len(event_ids) if batch.get('request_started_at') else 0
                await worker.record_manual_reference_page(batch, {}, reason=reason)
            await worker.record_reference_interruption(error)
        else:
            charge = response_object_charge(len(page.events))
            source = next((entry for entry in reversed(worker.metrics.get('recent_page_clocks', ()))
                           if entry['pull_id'] == page.pull_id and entry['attempt_id'] == page.attempt_id), {})
            await worker.record_manual_reference_page(batch,
                dict(source,pull_id=page.pull_id,attempt_id=page.attempt_id,
                     receipt_sha256=page.receipt_sha256,charged_objects=charge),
                received_at=page.received_at, returned=[event['event_id'] for event in page.events])
        finally:
            if charge:
                self.attempted.update(dict.fromkeys(event_ids, at))
                # Spend the same working allocation this page would have used
                # on a scheduled run, after any pacing debt already owed.
                self.next_scan = max(max(self.next_scan or at, at) + self.spacing(plan, charge),
                                     worker.now() + REQUEST_SPACING)
                self.plan(worker.now(), horizon, object_limit=DISTANT_EVENT_BATCH)
                worker.quote_lane['next_working_due_at'] = (self.next_due_at.isoformat() if self.next_due_at else None)
                worker.quote_lane['next_working_check_at'] = (max(self.next_due_at, self.next_scan).isoformat()
                                                             if self.next_due_at else None)
        return True

    def plan(self, at, horizon, *, object_limit=DISTANT_EVENT_BATCH, expand_distant=False):
        worker = self.worker
        until = at + timedelta(seconds=horizon) if horizon is not None else None
        leagues = aggregate_scope(worker.service.config)
        self.attempted = {
            eid: when
            for eid, when in self.attempted.items()
            if at - when < REFRESH_PERIOD
        }
        due_events, deadlines = [], []
        for eid, event in worker.events.items():
            starts = stamp(event["starts_at"])
            if (event['league'] not in leagues or starts <= at or (until is not None and starts > until)
                    or not worker.event_in_scope(event, at)):
                continue
            working = stamp(event.get("working_poll_at", event["received_at"]))
            last_polled = stamp(event["last_polled_at"]) if event.get("last_polled_at") else working
            due = max(working, last_polled, self.attempted.get(eid, working)) + REFRESH_PERIOD
            if due >= starts:
                continue
            deadlines.append(due)
            if due <= at:
                due_events.append((due, eid, starts <= at + PRIORITY_WINDOW))
        due_events.sort()
        self.due_at = due_events[0][0] if due_events else None
        self.next_due_at = min(deadlines, default=None)
        if not due_events:
            return [], False
        _, first, near_start = due_events[0]
        # One bounded alternate rejection must not starve the main market.
        # Retry only at the next ordinary turn, with the same budget guards.
        if worker.events[first].get('working_retry_main'):
            return [first], False
        # A distant event repeatedly at the front of a main-only batch
        # otherwise never gets alternate prices. Use its own paid turn
        # when the previous duration fits the existing single-object pace.
        if near_start or (expand_distant and (worker.events[first].get('working_main_only')
                                             or not any(near for _, _, near in due_events))):
            return [first], True
        # Batch only consecutive oldest main-line requests. An alternate-line
        # request retains its turn and never changes which event is due first.
        event_ids = []
        for *_, eid, include_alternates in due_events[:object_limit]:
            if include_alternates or (expand_distant and worker.events[eid].get('working_main_only')):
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
        if controls['stopped'] or controls['source_paused']:
            return False
        if getattr(worker, 'availability_in_progress', False):
            # No ordinary attempt happened. Keep the due events and scan
            # clocks intact even if a check began while reading the schedule.
            return False
        manual = worker.metrics.get('manual_reference_refresh') or {}
        if manual.get('state') in ('queued','running'):
            return await self._manual_turn(status, at, manual)
        if self.next_scan and at < self.next_scan:
            return False
        plan = status.get('ordinary_poll_plan')
        maximum = min(DISTANT_EVENT_BATCH, max(1, plan['available'])) if plan is not None else DISTANT_EVENT_BATCH
        horizon = status['settings']['monitor_horizon_seconds']
        spacing = self.spacing(plan, 1)
        # A distant venue main line can be an alternate at every sportsbook.
        # Spend a single working-event slot on its full ladder when the paced
        # interval covers the last turn plus the mandatory post-request gap.
        # Retain batches under pressure. A prior main-only turn can earn
        # a single-event refresh. Never expand a multi-event response.
        expand = bool(plan and plan['working_objects_per_day'] and spacing > REQUEST_SPACING + self.last_turn_duration)
        event_ids, include_alternates = self.plan(at, horizon, object_limit=maximum, expand_distant=expand)
        self.next_scan = at + spacing
        try:
            if not event_ids:
                # The previous paid turn's pacing deadline has passed. An
                # empty scan incurs no new debt. Recheck all guards at due time.
                if self.next_due_at:
                    self.next_scan = min(self.next_scan, self.next_due_at)
                self.skip('no_due_active_events', dict(attempted_at=at.isoformat()), update_status=False)
                return False
            return await self._refresh_turn(event_ids, include_alternates, plan, at)
        finally:
            if event_ids:
                # Considered events have advanced their attempt clock. The
                # completed turn retains its own deadline in its evidence.
                self.plan(worker.now(), horizon, object_limit=maximum)
            if (lane := worker.metrics.get('quote_lane')) is not None:
                due = self.next_due_at
                lane['next_working_due_at'] = due.isoformat() if due else None
                lane['next_working_check_at'] = max(due, self.next_scan).isoformat() if due else None

    async def _isolated_rejection(self, error, event_ids, at):
        from app.diagnostics import failure
        from .bulk_checkpoint import owned_thread

        # Only a scheduled exact request can isolate an alternate error.
        # A failed receipt never advances a price, clears a pause or pays a bill.
        if not isinstance(error, InvalidProviderPage) or not error.exposure_reserved:
            return False
        event = error.rejected_event
        if not event or event_ids != [event['event_id']]:
            return False
        key = event['event_id']
        prior = self.worker.events.get(key)
        if (not prior or prior['league'] != event['league'] or event['phase'] != 'pregame'
                or prior.get('teams') != event['teams']
                or prior.get('game_number') != event.get('game_number')
                or stamp(prior['starts_at']) != stamp(event['starts_at'])
                or any(event['status'].get(flag) for flag in (
                    'cancelled', 'canceled', 'ended', 'completed', 'postponed', 'delayed', 'suspended', 'finalized'))
                or not at <= stamp(event['received_at']) < stamp(event['starts_at'])):
            return False
        try:
            if not await owned_thread(self.worker.reject_reference, event, error.stage):
                return False
        except Exception as exc:
            failure(__name__, 'sgo_event_rejection', exc)
            return False
        if error.stage == 'alternate_bounds':
            self.worker.events[key] = dict(prior, working_retry_main=True)
        lane = self.worker.quote_lane
        lane.setdefault('rejected_events', {})[key] = dict(reason=error.stage, received_at=event['received_at'])
        lane.update(state='quiet', phase='schedule', reason='sgo_event_rejected')
        return True

    async def _refresh_turn(self, event_ids, include_alternates, plan, at):
        from app.diagnostics import failure
        from psycopg import Error as DatabaseError

        worker = self.worker
        timing = dict(due_at=self.due_at.isoformat(), attempted_at=at.isoformat(), include_alternates=include_alternates,
                      overdue=at > self.due_at)
        if plan is not None and (not plan['available'] or not plan['working_objects_per_day']):
            self.skip(plan['reason'] or 'sgo_ordinary_daily_planning_limit', timing)
            return False
        # A considered batch relinquishes its turn even when admission refuses
        # it. Rotate past failures without changing any source clock.
        self.attempted.update(dict.fromkeys(event_ids, at))
        try:
            admit_dispatch(worker, len(event_ids))
        except ActivityBudgetDelayed as exc:
            self.skip(str(exc), timing)
            return False

        params = worker.params(event_ids=event_ids, include_alternates=include_alternates)
        worker.metrics["dashboard_reference_refresh"] = dict(state="in_flight", **timing)
        try:
            page = await worker._fetch(params)
        except (ActivityBudgetDelayed, AccountAdmissionDelayed) as exc:
            self.skip(exc.reason_code if isinstance(exc, AccountAdmissionDelayed) else str(exc), timing)
            if interrupted := getattr(worker, 'record_reference_interruption', None):
                await interrupted(exc)
            return False
        except PregameWindowClosed:
            self.skip('pregame_window_closed', timing)
            return False
        except (RuntimeError, ValueError, DatabaseError) as exc:
            failure(__name__, "native_reference_refresh", exc)
            if include_alternates and await self._isolated_rejection(exc, event_ids, at):
                self.skip(exc.stage, dict(timing, rejected_event_id=event_ids[0]))
            else:
                self.skip(bounded_failure_reason(exc), timing)
                if interrupted := getattr(worker, 'record_reference_interruption', None):
                    await interrupted(exc)
            self.next_scan = at + self.spacing(plan, len(event_ids))
        else:
            charged = response_object_charge(len(page.events))
            self.next_scan = at + self.spacing(plan, charged)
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
            finished = worker.now()
            self.last_turn_duration = max(timedelta(0), finished - at)
            self.next_scan = max(self.next_scan, finished + REQUEST_SPACING)
        return True
