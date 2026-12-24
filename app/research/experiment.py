"""Durable first-observation / T−10 experiment, with checkpoint-only retention.

The collector owns acquisition. These functions only schedule, freeze and read
evidence. Browser reads cannot activate scheduling or dispatch provider calls.
"""
from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.collection.current_storage_policy import (
    require_sql_runway as _storage_runway, sql_runway_bytes as sql_runway_bytes,
)
from app.storage.store import encoded, hashed, stamp
from app.comparison.fee_mode import read as read_fee_mode
from app.comparison.reference_scope import REQUEST_BOOKS, VERSION as REFERENCE_SCOPE_VERSION
from . import records
from .experiment_evidence import (
    GAME_METADATA_BYTES, pack, pack_checkpoint, references, unpack,
)

VERSION = "first-observed-24h-vs-tminus10-screen-ev-1"
LOCK = 901114
MAX_ACTIVE_GAMES = 512
RECORD_BYTE_CAP = 1024 * 1024
LATE_SECONDS = 600
LATE_TOLERANCE_SECONDS = 60
LATE_LEAD = timedelta(seconds=LATE_SECONDS)
LATE_WINDOW = timedelta(seconds=LATE_TOLERANCE_SECONDS)
OUTCOME_OFFSETS = (3 * 3600, 4 * 3600, 6 * 3600, 12 * 3600, 24 * 3600)
OUTCOME_WINDOW_SECONDS = 900
OUTCOME_RECOVERY_AGE = timedelta(days=7)
OUTCOME_CAPACITY_REFUSAL = 'research_retention_capacity_before_dispatch'
CLAIM_TIMEOUT_SECONDS = 120
MAX_EVENT_BYTES = 8192
MIN_CHECKPOINT_RUNWAY = 64 * 1024
LATE_BATCH_SIZE = 25
LATE_STORAGE_FORECAST_HORIZON = timedelta(days=1)
# Task row updates can allocate physical PostgreSQL pages before the first
# manifest transfers bytes from its per-game hold.
LATE_STORAGE_METADATA_RUNWAY = 256 * 1024
RETENTION_VERSION = 'checkpoint-and-market-witness-9'
# Full checkpoint and conservative market publication admission estimates,
# calibrated against completed hosted captures.
# Early snapshots, especially for college basketball, can omit most late lines.
LATE_CHECKPOINT_MIB = {'NBA': 8, 'NCAAB': 5, 'NCAAF': 7, 'NFL': 7, 'NHL': 2}
DEFAULT_LATE_CHECKPOINT_MIB = 8


def _retention_policy():
    return dict(version=RETENTION_VERSION, checkpoints_only=True,
        shared_inputs='content_addressed_nested_JSON', no_automatic_eviction=True,
        total_byte_cap=records.TOTAL_BYTE_CAP, max_games=MAX_ACTIVE_GAMES,
        game_limit_scope='active_current_schedule_tasks',
        metadata_bytes_per_game=GAME_METADATA_BYTES,
        metadata_scope='allocated_game_task_accounting_relations_plus_pending_or_claimed_current_schedule_growth',
        late_reservation='larger_of_early_paired_estimate_with_margin_or_observed_late_packet_floor',
        optional_save_commitment='pending_top_ups_for_eligible_late_windows_in_next_24_hours',
        late_metadata_runway_bytes=LATE_STORAGE_METADATA_RUNWAY,
        late_reservation_floor_mib=dict(LATE_CHECKPOINT_MIB, other=DEFAULT_LATE_CHECKPOINT_MIB))


def late_checkpoint_bytes(league):
    return LATE_CHECKPOINT_MIB.get(league, DEFAULT_LATE_CHECKPOINT_MIB) * 1024 * 1024


def late_storage_top_up(league, reserved, *, claimed):
    return 0 if claimed else max(0, late_checkpoint_bytes(league) - reserved)


def utc():
    return datetime.now(timezone.utc)


def clock(value):
    return stamp(value).astimezone(timezone.utc).isoformat()


def _lock(db):
    records._writer_lock(db)
    db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))


def _dbclock(db):
    return db.execute("SELECT clock_timestamp() now").fetchone()["now"]


def _get(db, identity):
    row = db.execute("SELECT * FROM public.ev_experiment_record WHERE id=%s", (identity,)).fetchone()
    if not row or hashed(row["payload"]) != identity:
        raise ValueError("experiment_record_integrity")
    if references(row["payload"]) != set(row["refs"]):
        raise ValueError("experiment_record_dependencies")
    return row


def _closure(db, roots):
    if not roots:
        return {}
    rows = db.execute("""WITH RECURSIVE closure AS (
        SELECT * FROM public.ev_experiment_record WHERE id=ANY(%s)
        UNION
        SELECT r.* FROM public.ev_experiment_record r
        JOIN closure parent ON r.id=ANY(parent.refs)
    ) SELECT * FROM closure ORDER BY recorded_at,id""", (list(set(roots)),))
    result = {}
    for row in rows:
        if hashed(row["payload"]) != row["id"] or len(encoded(row["payload"])) != row["payload_bytes"]:
            raise ValueError("experiment_record_integrity")
        if references(row["payload"]) != set(row["refs"]):
            raise ValueError("experiment_record_dependencies")
        result[row["id"]] = row
    if any(identity not in result for identity in roots):
        raise ValueError("experiment_record_missing")
    return result


def _value(row, index):
    return unpack(row["payload"]["value"], index)


def _admit(db, size, *, reserve=0, committed=False):
    if committed:
        from app.storage.acquisition_snapshot import ORDINARY_PAGE_LEASE

        runway = late_storage_commitments(db, horizon=ORDINARY_PAGE_LEASE, include_holds=True)
        sibling_bytes = runway["capacity_bytes"] + ordinary_page_runway()
        _storage_runway(db, size + reserve + sibling_bytes)
        return
    used = records.retention_usage(db, protect_late=True)
    if used["total"] + used["reserved"] + size + reserve > records.TOTAL_BYTE_CAP:
        raise ValueError("research_retention_capacity")
    _storage_runway(db, size + reserve + optional_write_reservation(used))


def ordinary_page_runway():
    from app.storage.acquisition_snapshot import ORDINARY_LEASE_METADATA_BYTES, ORDINARY_PAGE_BYTES

    # The provider request owner serializes ordinary pages. Preserve a full
    # page's physical write budget through lease, dispatch and receipt.
    return ORDINARY_PAGE_BYTES + ORDINARY_LEASE_METADATA_BYTES


def optional_write_reservation(usage):
    return ordinary_page_runway() + usage.get("late_capacity_bytes", 0)


def _write(db, kind, value, *, game_id=None, checkpoint=None, reserve=0, summary=None, committed=False):
    root, blobs = pack_checkpoint(value) if kind == "checkpoint" else pack(value)
    body = dict(version=VERSION, kind=kind, game_id=game_id, checkpoint=checkpoint, value=root)
    if summary is not None:
        body["summary"] = summary
    wire = encoded(body)
    identity = sha256(wire).hexdigest()
    bodies = dict(blobs)
    bodies[identity] = body
    existing = {row["id"] for row in db.execute(
        "SELECT id FROM public.ev_experiment_record WHERE id=ANY(%s)", (list(bodies),))}
    new = [(key, payload) for key, payload in bodies.items() if key not in existing]
    payloads = {key: wire if key == identity else encoded(payload) for key, payload in new}
    if any(len(payload) > RECORD_BYTE_CAP for payload in payloads.values()):
        raise ValueError("research_record_capacity")
    total = sum(map(len, payloads.values()))
    if new or reserve:
        _admit(db, total, reserve=reserve, committed=committed)
    if new:
        with db.cursor() as cursor:
            cursor.executemany("""INSERT INTO public.ev_experiment_record
                (id,kind,game_id,checkpoint,payload_bytes,refs,payload)
                VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING""", [
                (key, payload["kind"], game_id if payload["kind"] != "blob" else None,
                 checkpoint if payload["kind"] != "blob" else None,
                 len(payloads[key]), sorted(references(payload)), Jsonb(payloads[key], dumps=bytes))
                for key, payload in new])
    return identity, total


def _account_refusal(db, reason, source_event_id=None, at=None):
    db.execute("""UPDATE public.ev_experiment_accounting SET discovery_refusals=discovery_refusals+1,
        last_refused_at=%s,last_reason=%s,last_source_event_id=%s WHERE singleton""",
        (at or utc(), str(reason)[:160], str(source_event_id)[:256] if source_event_id else None))


def activate(db, *, at=None):
    at = at or utc()
    with db.transaction():
        _lock(db)
        mode = read_fee_mode(db)
        row = db.execute("SELECT policy_id FROM public.ev_experiment_accounting WHERE singleton").fetchone()
        if row["policy_id"]:
            index = _closure(db, [row["policy_id"]])
            previous = _value(index[row["policy_id"]], index)
            retention_current = previous.get('retention', {}).get('version') == RETENTION_VERSION
            if (previous.get('requested_scope_version') == REFERENCE_SCOPE_VERSION
                    and previous['requested_scope']['bookmakers'] == list(REQUEST_BOOKS)
                    and previous.get('fee_mode') == mode and retention_current):
                return dict(previous, id=row['policy_id'])
            # Scope changes append a new policy for future games. Existing
            # declarations stay immutable. New dispatches enforce source restrictions.
            policy = deepcopy(previous)
            if (previous.get('requested_scope_version') != REFERENCE_SCOPE_VERSION
                    or previous['requested_scope']['bookmakers'] != list(REQUEST_BOOKS)):
                policy['requested_scope'] = dict(previous['requested_scope'], bookmakers=list(REQUEST_BOOKS))
                policy['requested_scope_version'] = REFERENCE_SCOPE_VERSION
                policy['scope_activated_at'] = clock(at)
                policy['scope_transition'] = dict(previous_policy_id=row['policy_id'], changed_at=clock(at),
                    existing_games='retain_declared_policy_and_record_actual_request_scope',
                    probability_policy='unchanged')
            if previous.get('fee_mode') != mode:
                policy['fee_mode'] = deepcopy(mode)
                policy['fee_mode_transition'] = dict(previous_policy_id=row['policy_id'], changed_at=clock(at),
                    existing_evidence='immutable; each_new_checkpoint_freezes_its_actual_fee_mode')
            if not retention_current:
                policy['retention'] = _retention_policy()
                policy['retention_transition'] = dict(previous_policy_id=row['policy_id'], changed_at=clock(at),
                    existing_evidence='immutable; existing_late_reservations_preserved')
            policy['fee_mode_rule'] = 'declared_mode_is_context; each_checkpoint_freezes_actual_mode; no_retroactive_recalculation'
            identity, _ = _write(db, 'policy', policy)
            db.execute('UPDATE public.ev_experiment_accounting SET policy_id=%s WHERE singleton', (identity,))
            return dict(policy, id=identity)
        from app.comparison.current_pregame import REFERENCE_POLICY, COHERENT_POLICY
        policy = dict(version=VERSION, activated_at=clock(at), early=dict(
            rule="first_new_received_event_observation_after_activation_with_start_within_24h",
            window_seconds=86400, baseline="frozen_once; actual_first_observation_not_assumed_Tminus24h",
            existing_games="first_new_received_page_after_activation; older_source_receipts_not_backfilled"),
            late=dict(target_seconds_before_start=LATE_SECONDS, window_start_offset_seconds=0,
                window_end_offset_seconds=LATE_TOLERANCE_SECONDS,
                late_discovery="freeze_one_actual_early_snapshot; late_missed_without_pre_target_baseline; no_second_request",
                cutoffs="dispatch,receipt,knowledge,and_actual_database_persistence_inside_window"),
            outcomes=dict(offsets_seconds=list(OUTCOME_OFFSETS), window_seconds=OUTCOME_WINDOW_SECONDS,
                max_requests=len(OUTCOME_OFFSETS), missed_windows="skip; no_catchup_burst"),
            selection=dict(rule="early_screen_EV>0 OR late_screen_EV>0", unknown="null; never_zero_or_negative",
                exact_bet="canonical_event+provider+original_book+venue+market+period+outcome+exact_line+settlement"),
            screen_policy=REFERENCE_POLICY, coherent_policy=COHERENT_POLICY,
            fee_mode=deepcopy(mode),
            fee_mode_rule='declared_mode_is_context; each_checkpoint_freezes_actual_mode; no_retroactive_recalculation',
            requested_scope_version=REFERENCE_SCOPE_VERSION, scope_activated_at=clock(at),
            requested_scope=dict(bookmakers=list(REQUEST_BOOKS), includeAltLines=True,
                odd_ids=["points-all-game-ou-over","points-all-game-ou-under","points-away-game-ml-away",
                    "points-away-game-sp-away","points-home-game-ml-home","points-home-game-sp-home"]),
            reschedules="preserve_early; append_schedule; retarget_late; mark_settlement_continuity_unverified",
            retention=_retention_policy(),
            scheduling_transition=dict(from_policy=records.VERSION, from_default_horizon_seconds=3600,
                retired_at=clock(at), to_policy=VERSION, historical_records="unchanged_and_readable"))
        identity, _ = _write(db, "policy", policy)
        db.execute("UPDATE public.ev_experiment_accounting SET policy_id=%s,activated_at=%s WHERE singleton", (identity, at))
        return dict(policy, id=identity)


def _event(event):
    value = deepcopy(event)
    value["provider"] = value.get("provider") or "sportsgameodds"
    value["source_event_id"] = value.get("source_event_id") or value.get("native_event_id")
    for key in ("source_event_id", "event_id", "league", "starts_at", "home", "away"):
        if not value.get(key):
            raise ValueError("experiment_exact_event_required")
    value["starts_at"] = clock(value["starts_at"])
    value["source_metadata_received_at"] = value.get("source_metadata_received_at") or value.get("source_received_at")
    value["status"] = dict(value.get("status") or {})
    if len(encoded(value)) > MAX_EVENT_BYTES:
        raise ValueError("experiment_event_metadata_capacity")
    return value


def _game_identity(event):
    return hashed([VERSION, event["provider"], event["source_event_id"],
                   event["league"], event["home"], event["away"]])


def _pregame_start(db, event):
    starts = stamp(event["starts_at"])
    if event["provider"] != "sportsgameodds":
        return starts
    row = db.execute("""SELECT starts_at FROM public.pregame_clock
        WHERE (source_event_id,source_starts_at)=(%s,%s)""", (event["source_event_id"], starts)).fetchone()
    return row["starts_at"] if row else starts


def _schedule_value(db, event, *, at, previous=None):
    starts = stamp(event["starts_at"])
    kickoff = _pregame_start(db, event)
    return dict(event=event, observed_at=clock(at), previous_schedule_id=previous,
                starts_at=clock(starts), pregame_starts_at=clock(kickoff), target_at=clock(kickoff-LATE_LEAD),
                deadline_at=clock(kickoff-LATE_LEAD+LATE_WINDOW),
                cancelled=event["status"].get("cancelled") is True)


def record_board_schedule(db, event, tracked, *, at):
    """Retain occurrence metadata for grading without registering a Data capture."""
    event = _event(event)
    game_id = _game_identity(event)
    if tracked and tracked["game_id"] != game_id:
        raise ValueError("experiment_event_identity_changed")
    policy = db.execute("SELECT policy_id FROM public.ev_experiment_accounting WHERE singleton").fetchone()
    if not policy["policy_id"]:
        policy["policy_id"] = activate(db, at=at)["id"]
    previous = tracked["tracked_schedule_id"] if tracked else None
    schedule = _schedule_value(db, event, at=at, previous=previous)
    schedule_id, size = _write(db, "schedule", schedule, game_id=game_id)
    if not tracked:
        db.execute("""INSERT INTO public.ev_experiment_game
            (id,policy_id,provider,source_event_id,event,discovered_at,first_observed_at,schedule_id,unique_payload_bytes,state)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,'paper_only')""",
            (game_id, policy["policy_id"], event["provider"], event["source_event_id"], Jsonb(event),
             at, at, schedule_id, size))
    elif tracked["tracked_state"] == "paper_only":
        db.execute("""UPDATE public.ev_experiment_game SET event=%s,schedule_id=%s,
            unique_payload_bytes=unique_payload_bytes+%s,updated_at=clock_timestamp() WHERE id=%s""",
            (Jsonb(event), schedule_id, size, game_id))
    return game_id, schedule_id


def _active_game_count(db, at):
    """Count games that still have a capture or a bounded result window."""
    outcome_start_floor = at - timedelta(seconds=OUTCOME_OFFSETS[-1] + OUTCOME_WINDOW_SECONDS)
    return db.execute("""SELECT count(DISTINCT t.game_id) n FROM public.ev_experiment_task t
        JOIN public.ev_experiment_game g ON (g.id,g.schedule_id)=(t.game_id,t.schedule_id)
        WHERE g.state<>'cancelled' AND t.state IN ('pending','claimed')
          AND (t.deadline_at>=%s OR (t.checkpoint='outcome'
            AND t.slot_index<%s AND t.attempts<%s
            AND (g.event->>'starts_at')::timestamptz>=%s))""",
        (at, len(OUTCOME_OFFSETS), len(OUTCOME_OFFSETS), outcome_start_floor)).fetchone()['n']


def discover(db, events, *, at=None):
    from . import result_scope

    at = at or utc()
    policy = activate(db, at=at)
    result = dict(discovered=0, rescheduled=0, cancelled=0, outside_window=0, refused=0)
    for incoming in events:
        event = _event(incoming)
        try:
            with db.transaction():
                _lock(db)
                row = db.execute("""SELECT g.*, g.state<>'cancelled' AND EXISTS (
                    SELECT 1 FROM public.ev_experiment_task t
                    WHERE (t.game_id,t.schedule_id)=(g.id,g.schedule_id)
                        AND t.state IN ('pending','claimed')) metadata_reserved
                    FROM public.ev_experiment_game g WHERE provider=%s AND source_event_id=%s FOR UPDATE OF g""",
                                 (event["provider"], event["source_event_id"])).fetchone()
                if not row or row["state"] == "paper_only":
                    if not 0 < (stamp(event["starts_at"])-at).total_seconds() <= 86400:
                        result["outside_window"] += 1
                        continue
                    if event["status"].get("cancelled") is not True and _active_game_count(db, at) >= MAX_ACTIVE_GAMES:
                        raise ValueError("experiment_game_capacity")
                    event["discovery_kind"] = event.get("discovery_kind") or (
                        "new_received_event" if event.get("source_metadata_received_at") and
                        stamp(event["source_metadata_received_at"]) >= stamp(policy["activated_at"]) else "policy_activation_existing_game")
                    game_id = _game_identity(event)
                    if row and row["id"] != game_id:
                        raise ValueError("experiment_event_identity_changed")
                    schedule = _schedule_value(db, event, at=at, previous=row["schedule_id"] if row else None)
                    growth = GAME_METADATA_BYTES if schedule["cancelled"] else 2 * GAME_METADATA_BYTES
                    schedule_id, size = _write(db, "schedule", schedule, game_id=game_id, reserve=growth)
                    state = "cancelled" if schedule["cancelled"] else "tracking"
                    if row:
                        db.execute("""UPDATE public.ev_experiment_game SET policy_id=%s,event=%s,
                            discovered_at=%s,first_observed_at=%s,schedule_id=%s,
                            unique_payload_bytes=unique_payload_bytes+%s,state=%s,updated_at=clock_timestamp()
                            WHERE id=%s""", (policy["id"], Jsonb(event), at, at, schedule_id, size, state, game_id))
                    else:
                        db.execute("""INSERT INTO public.ev_experiment_game
                            (id,policy_id,provider,source_event_id,event,discovered_at,first_observed_at,schedule_id,unique_payload_bytes,state)
                            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                            (game_id, policy["id"], event["provider"], event["source_event_id"],
                             Jsonb(event), at, at, schedule_id, size, state))
                    starts = stamp(event["starts_at"])
                    for checkpoint, target, deadline in (
                        ("early", at, starts),
                        ("late", stamp(schedule["target_at"]), stamp(schedule["deadline_at"])),
                    ):
                        state = "cancelled" if schedule["cancelled"] else "missed" if checkpoint == "late" and at >= target else "pending"
                        db.execute("""INSERT INTO public.ev_experiment_task
                            (game_id,checkpoint,schedule_id,state,target_at,deadline_at,last_reason)
                            VALUES(%s,%s,%s,%s,%s,%s,%s)""", (game_id, checkpoint, schedule_id,
                            state, target, deadline, "late_discovery_no_pre_target_baseline" if state == "missed" else "cancelled" if state == "cancelled" else None))
                    _admit(db, 0)
                    result_scope.schedule(db, game_id, at=at)
                    result["discovered"] += 1
                else:
                    if any(event[key] != row["event"][key] for key in ("home", "away", "league")):
                        raise ValueError("experiment_event_identity_changed")
                    old_cancel = row["event"].get("status", {}).get("cancelled") is True
                    cancelled = event["status"].get("cancelled") is True
                    changed = stamp(event["starts_at"]) != stamp(row["event"]["starts_at"])
                    if not changed and cancelled == old_cancel:
                        continue
                    schedule = _schedule_value(db, event, at=at, previous=row["schedule_id"])
                    growth = GAME_METADATA_BYTES if not cancelled and not row["metadata_reserved"] else 0
                    if cancelled or at > stamp(schedule["deadline_at"]):
                        db.execute("UPDATE public.ev_experiment_game SET late_reserved_bytes=0 WHERE id=%s", (row["id"],))
                    # Recording authoritative schedule changes can release a
                    # hold. The shared commitment must not block that update.
                    schedule_id, size = _write(db, "schedule", schedule, game_id=row["id"],
                                               reserve=growth, committed=True)
                    db.execute("""UPDATE public.ev_experiment_game SET event=%s,schedule_id=%s,
                        state=%s,unique_payload_bytes=unique_payload_bytes+%s,updated_at=clock_timestamp() WHERE id=%s""",
                        (Jsonb(event), schedule_id, "cancelled" if cancelled else "rescheduled", size, row["id"]))
                    starts = stamp(event["starts_at"])
                    if not row["early_id"]:
                        early_target = max(row["discovered_at"], starts-timedelta(hours=24))
                        early_deferred = early_target > at
                        early_state = "cancelled" if cancelled else "pending" if early_deferred else None
                        db.execute("""UPDATE public.ev_experiment_task SET schedule_id=%s,target_at=%s,deadline_at=%s,
                            state=COALESCE(%s,state),token=CASE WHEN %s THEN NULL ELSE token END,
                            last_reason=CASE WHEN %s THEN 'rescheduled_outside_24h; early_not_yet_frozen' ELSE last_reason END
                            WHERE game_id=%s AND checkpoint='early'""",
                            (schedule_id,early_target,starts,early_state,early_deferred or cancelled,early_deferred,row["id"]))
                    target, deadline = stamp(schedule["target_at"]), stamp(schedule["deadline_at"])
                    state = "cancelled" if cancelled else "missed" if at > deadline else "pending"
                    db.execute("""UPDATE public.ev_experiment_task SET schedule_id=%s,state=%s,target_at=%s,
                        deadline_at=%s,token=NULL,claimed_at=NULL,slot_index=0,result_id=NULL,
                        last_reason=%s,updated_at=clock_timestamp() WHERE game_id=%s AND checkpoint='late'""",
                        (schedule_id, state, target, deadline, "cancelled" if cancelled else
                         "rescheduled_after_checkpoint" if row["late_id"] else None, row["id"]))
                    if cancelled:
                        db.execute("UPDATE public.ev_experiment_task SET state='cancelled',last_reason='cancelled' WHERE game_id=%s AND checkpoint='early' AND state<>'captured'", (row["id"],))
                    current_game = db.execute("SELECT * FROM public.ev_experiment_game WHERE id=%s", (row["id"],)).fetchone()
                    result_scope.schedule_changed(db, current_game, at=at)
                    _comparison(db, current_game, committed=True)
                    _admit(db, 0)
                    result["cancelled"] += int(cancelled)
                    result["rescheduled"] += int(changed)
        except Exception as exc:
            if not records._retention_failure(exc) and str(exc) not in ("experiment_game_capacity", "experiment_event_identity_changed"):
                raise
            with db.transaction():
                _lock(db)
                _account_refusal(db, exc, event["source_event_id"], at)
            result["refused"] += 1
    return result


PENDING_EARLIER_CLOCK = """FROM public.pregame_clock clock
    JOIN public.ev_experiment_game g ON g.provider='sportsgameodds'
        AND (g.source_event_id,(g.event->>'starts_at')::timestamptz)=(clock.source_event_id,clock.source_starts_at)
    JOIN public.ev_experiment_task t ON (t.game_id,t.schedule_id)=(g.id,g.schedule_id)
    WHERE t.checkpoint='late' AND t.state='pending' AND clock.starts_at-%(lead)s<t.target_at
"""


def advance_pending_late_windows(db, *, at):
    """Move untouched tasks earlier and release reservations for missed windows."""
    params = dict(at=at, lead=LATE_LEAD, window=LATE_WINDOW)
    if not db.execute("SELECT 1 " + PENDING_EARLIER_CLOCK + "LIMIT 1", params).fetchone():
        return
    with db.transaction():
        _lock(db)
        db.execute("""WITH earlier AS MATERIALIZED (
            SELECT t.game_id,clock.starts_at-%(lead)s AS target_at,
                clock.starts_at-%(lead)s+%(window)s AS deadline_at,g.early_id
            """ + PENDING_EARLIER_CLOCK + """
        ), moved AS (
            UPDATE public.ev_experiment_task t SET target_at=e.target_at,deadline_at=e.deadline_at,
                state=CASE WHEN miss.reason IS NULL THEN 'pending' ELSE 'missed' END,
                last_reason=COALESCE(miss.reason,'earlier_confirmed_pregame_start'),updated_at=clock_timestamp()
            FROM earlier e LEFT JOIN public.ev_experiment_record early ON early.id=e.early_id
            CROSS JOIN LATERAL (SELECT CASE
                WHEN COALESCE((early.payload#>>'{summary,known_at}')::timestamptz,early.recorded_at)>=e.target_at
                    THEN 'early_baseline_after_target'
                WHEN e.deadline_at<%(at)s THEN 'checkpoint_window_missed'
            END AS reason) miss
            WHERE t.game_id=e.game_id AND t.checkpoint='late'
            RETURNING t.game_id,t.state
        )
        UPDATE public.ev_experiment_game g SET late_reserved_bytes=0
        FROM moved WHERE moved.game_id=g.id AND moved.state='missed'""", params)


def reserved_late_objects(db, *, at=None, through=None):
    at = at or utc()
    through = through or at + timedelta(seconds=900)
    return db.execute("""SELECT count(*) n FROM public.ev_experiment_task
        WHERE checkpoint='late' AND state IN ('pending','claimed') AND target_at<=%s AND deadline_at>=%s""",
        (through, at)).fetchone()["n"]


def late_schedule_pressure(db, *, at, through):
    """Keep captured windows protected until their deadline without reserving demand."""
    windows = {(row["target_at"], row["deadline_at"]): row["tasks"] for row in db.execute(
        """SELECT target_at,deadline_at,count(*) FILTER (WHERE late.state IN ('pending','claimed')) tasks
        FROM public.ev_experiment_task late
        WHERE checkpoint='late' AND target_at<=%s AND deadline_at>=%s
          AND (late.state IN ('pending','claimed') OR (late.state='captured' AND late.target_at<=%s))
          AND NOT EXISTS (SELECT 1 FROM public.ev_experiment_task early WHERE early.game_id=late.game_id
                          AND early.checkpoint='early' AND early.state IN ('pending','claimed'))
        GROUP BY target_at,deadline_at ORDER BY target_at,deadline_at""", (through, at, at))}
    return dict(windows=windows, objects=sum(windows.values()))


def late_storage_commitments(db, *, at=None, horizon=LATE_STORAGE_FORECAST_HORIZON, include_holds=False):
    """Return claim top-ups and the shared allowance to leave for them."""
    at = at or utc()
    rows = db.execute("""SELECT late.state,late.target_at,late.deadline_at,
            g.late_reserved_bytes,g.event->>'league' AS league
        FROM public.ev_experiment_task late
        JOIN public.ev_experiment_game g ON g.id=late.game_id AND g.schedule_id=late.schedule_id
        WHERE late.checkpoint='late' AND late.state IN ('pending','claimed')
          AND late.deadline_at >= %s AND late.target_at <= %s
          AND g.event#>'{status,cancelled}' IS DISTINCT FROM 'true'::jsonb
          AND NOT EXISTS (SELECT 1 FROM public.ev_experiment_task early WHERE early.game_id=late.game_id
                          AND early.checkpoint='early' AND early.state IN ('pending','claimed'))
        ORDER BY late.target_at,late.deadline_at""", (at, at + horizon))
    next_group = total = held = 0
    through = None
    for row in rows:
        additional = late_storage_top_up(row['league'], row['late_reserved_bytes'],
                                         claimed=row['state'] == 'claimed')
        total += additional
        held += row['late_reserved_bytes']
        if through is None or row['target_at'] <= through:
            through = max(through or at, row['deadline_at'])
            next_group += additional
    metadata = LATE_STORAGE_METADATA_RUNWAY if through is not None else 0
    plan = dict(next_group_bytes=next_group, scheduled_bytes=total, protected_bytes=total + metadata)
    if include_holds:
        plan['capacity_bytes'] = total + metadata + held
    return plan


def task_authorized(db, token, *, at=None, verified_only=False):
    at = at or utc()
    row = db.execute("""SELECT t.*,g.event,g.schedule_id current_schedule FROM public.ev_experiment_task t
        JOIN public.ev_experiment_game g ON g.id=t.game_id WHERE t.token=%s AND t.state='claimed'""", (token,)).fetchone()
    if verified_only and (not row or row['checkpoint'] != 'outcome'):
        return False
    if row and row['checkpoint'] == 'outcome':
        from . import result_scope

        if result_scope.reason(db, row, verified='only' if verified_only else 'active'):
            return False
    return bool(row and row["schedule_id"] == row["current_schedule"]
                and not row["event"].get("status", {}).get("cancelled")
                and (row["checkpoint"] != "late" or token in authorized_late_tokens(db, (token,), at=at))
                and row["target_at"] <= at <= row["deadline_at"])


def authorized_late_tokens(db, tokens, *, at):
    return {row["token"] for row in db.execute("""
        SELECT t.token FROM public.ev_experiment_task t
        JOIN public.ev_experiment_game g ON g.id=t.game_id
        WHERE t.token=ANY(%s) AND t.state='claimed' AND t.checkpoint='late'
          AND t.schedule_id=g.schedule_id AND t.target_at<=%s AND t.deadline_at >=%s
          AND g.event#>'{status,cancelled}' IS DISTINCT FROM 'true'::jsonb
          AND NOT EXISTS (SELECT 1 FROM public.pregame_clock clock
              WHERE g.provider='sportsgameodds' AND (clock.source_event_id,clock.source_starts_at)=
                  (g.source_event_id,(g.event->>'starts_at')::timestamptz) AND clock.starts_at<t.target_at+%s)
          AND NOT EXISTS (SELECT 1 FROM public.ev_experiment_task early WHERE early.game_id=t.game_id
                          AND early.checkpoint='early' AND early.state IN ('pending','claimed'))
        """, (list(tokens), at, at, LATE_LEAD))}


def _advance_outcome(db, task, event, at, *, reason=None):
    index = task["slot_index"] + 1
    # The first expired pending slot was never attempted either.
    skipped = task["skipped_windows"] + int(task.get("state") == "pending")
    starts = stamp(event["starts_at"])
    while index < len(OUTCOME_OFFSETS) and starts + timedelta(seconds=OUTCOME_OFFSETS[index]+OUTCOME_WINDOW_SECONDS) < at:
        index += 1
        skipped += 1
    if index >= len(OUTCOME_OFFSETS):
        db.execute("UPDATE public.ev_experiment_task SET state='exhausted',token=NULL,claimed_at=NULL,slot_index=%s,skipped_windows=%s,last_reason=%s,updated_at=clock_timestamp() WHERE game_id=%s AND checkpoint='outcome'",
                   (index, skipped, reason or "postgame_followup_exhausted", task["game_id"]))
    else:
        target = starts + timedelta(seconds=OUTCOME_OFFSETS[index])
        db.execute("UPDATE public.ev_experiment_task SET state='pending',token=NULL,claimed_at=NULL,slot_index=%s,skipped_windows=%s,target_at=%s,deadline_at=%s,last_reason=%s,updated_at=clock_timestamp() WHERE game_id=%s AND checkpoint='outcome'",
                   (index, skipped, target, target+timedelta(seconds=OUTCOME_WINDOW_SECONDS), reason, task["game_id"]))


def recover_refused_outcome(db, *, at, leagues, scope_reconciled=False, outcome_games=None):
    """Reopen one recent, never-dispatched outcome after storage recovers."""
    from . import result_scope

    if not scope_reconciled:
        result_scope.reconcile(db, at=at, game_ids=outcome_games)
    selection = """SELECT t.game_id,t.schedule_id,g.event FROM public.ev_experiment_task t
        JOIN public.ev_experiment_game g ON (g.id,g.schedule_id)=(t.game_id,t.schedule_id)
        WHERE t.checkpoint='outcome' AND t.state='refused' AND t.last_reason=%s
          AND t.attempts=0 AND t.refusals=1 AND t.result_id IS NULL AND g.outcome_id IS NULL
          AND g.state<>'cancelled' AND g.event#>'{status,cancelled}' IS DISTINCT FROM 'true'::jsonb
          AND g.event->>'league'=ANY(%s) AND t.target_at BETWEEN %s AND %s
          AND (%s::text[] IS NULL OR t.game_id=ANY(%s))
        ORDER BY EXISTS (SELECT 1 FROM public.paper_first_decision d
                         WHERE (d.game_id,d.schedule_id)=(t.game_id,t.schedule_id) AND d.state='trade') DESC,
                 t.target_at,t.game_id LIMIT 1"""
    params = (OUTCOME_CAPACITY_REFUSAL, list(leagues), at-OUTCOME_RECOVERY_AGE, at, outcome_games, outcome_games)
    if not db.execute(selection, params).fetchone():
        return None
    with db.transaction():
        _lock(db)
        row = db.execute(selection + ' FOR UPDATE OF t SKIP LOCKED', params).fetchone()
        if not row or result_scope.reason(db, row, verified='only' if outcome_games is not None else 'active'):
            return None
        try:
            _admit(db, MIN_CHECKPOINT_RUNWAY)
        except Exception as error:
            if not records._retention_failure(error):
                raise
            return None
        at = max(at, _dbclock(db))
        # Use the final slot. Refusal clocks remain evidence, and a paid or
        # failed recovery will not qualify for another recovery.
        db.execute("""UPDATE public.ev_experiment_task SET state='pending',target_at=%s,deadline_at=%s,
            slot_index=%s,updated_at=clock_timestamp()
            WHERE (game_id,schedule_id,checkpoint)=(%s,%s,'outcome')""",
            (at, at+timedelta(seconds=OUTCOME_WINDOW_SECONDS), len(OUTCOME_OFFSETS)-1,
             row['game_id'], row['schedule_id']))
        return at


def due(db, *, at=None, limit=1, late_only=False, recheck_clock=False, outcome_games=None):
    at = at or utc()
    if not late_only and outcome_games is None:
        from . import result_scope

        result_scope.reconcile(db, at=at)
    limit = max(1, min(LATE_BATCH_SIZE if late_only else 8, int(limit)))
    claimed = []
    # Idle polling must not queue behind, or acquire, the whole-database
    # research writer lock. If work becomes due later it is read next turn.
    work = db.execute("""SELECT 1 FROM public.ev_experiment_task t
        WHERE (%s::text[] IS NULL OR (checkpoint='outcome' AND game_id=ANY(%s)))
          AND ((state='pending' AND deadline_at<%s)
          OR (state='claimed' AND (deadline_at<%s OR claimed_at<%s))
          OR (state='pending' AND target_at<=%s AND (%s=false OR checkpoint='late')
              AND (checkpoint<>'late' OR NOT EXISTS (
                SELECT 1 FROM public.ev_experiment_task early
                WHERE early.game_id=t.game_id AND early.checkpoint='early' AND early.state IN ('pending','claimed')))))
        LIMIT 1""", (outcome_games, outcome_games, at, at, at-timedelta(seconds=CLAIM_TIMEOUT_SECONDS),
                     at, late_only)).fetchone()
    if not work:
        return claimed
    with db.transaction():
        _lock(db)
        if recheck_clock:
            at = max(at, _dbclock(db))
        overdue = list(db.execute("""SELECT t.*,g.event FROM public.ev_experiment_task t
            JOIN public.ev_experiment_game g ON g.id=t.game_id WHERE
            (%s::text[] IS NULL OR (t.checkpoint='outcome' AND t.game_id=ANY(%s)))
            AND ((t.state='pending' AND t.deadline_at<%s) OR
            (t.state='claimed' AND (t.deadline_at<%s OR t.claimed_at<%s))) FOR UPDATE OF t""",
            (outcome_games, outcome_games, at, at, at-timedelta(seconds=CLAIM_TIMEOUT_SECONDS))))
        for task in overdue:
            if task["checkpoint"] == "outcome":
                _advance_outcome(db, task, task["event"], at, reason="missed_postgame_window" if task["state"] == "pending" else "interrupted_postgame_attempt")
            else:
                why = "interrupted_after_claim; no_automatic_refetch" if task["state"] == "claimed" else "checkpoint_window_missed"
                if task["state"] == "pending" and task["last_reason"] in (
                        "research_sql_runway", "current_observation_disk_free_floor"):
                    why = task["last_reason"]
                db.execute("UPDATE public.ev_experiment_task SET state='missed',last_reason=%s,token=NULL,updated_at=clock_timestamp() WHERE game_id=%s AND checkpoint=%s",
                           (why, task["game_id"], task["checkpoint"]))
                if task["checkpoint"] == "late":
                    db.execute("UPDATE public.ev_experiment_game SET late_reserved_bytes=0 WHERE id=%s", (task["game_id"],))
        rows = db.execute("""SELECT t.*,g.event,g.late_reserved_bytes,g.policy_id FROM public.ev_experiment_task t JOIN public.ev_experiment_game g ON g.id=t.game_id
            WHERE t.state='pending' AND t.target_at<=%s AND t.deadline_at>=%s
              AND (%s=false OR t.checkpoint='late')
              AND (%s::text[] IS NULL OR (t.checkpoint='outcome' AND t.game_id=ANY(%s)))
              AND (t.checkpoint<>'late' OR NOT EXISTS (
                SELECT 1 FROM public.ev_experiment_task early
                WHERE early.game_id=t.game_id AND early.checkpoint='early' AND early.state IN ('pending','claimed')))
            ORDER BY CASE t.checkpoint WHEN 'late' THEN 0 WHEN 'early' THEN 1 ELSE 2 END,t.deadline_at,t.game_id
            LIMIT %s FOR UPDATE OF t SKIP LOCKED""", (at, at, late_only, outcome_games, outcome_games, limit))
        policies = {}
        optional_usage = None
        checked_protected_runway = False
        window = None
        for row in rows:
            if late_only:
                row_window = (row["target_at"], row["deadline_at"])
                if window is not None and row_window != window:
                    break
                window = row_window
            if row["checkpoint"] == "outcome" and row["attempts"] >= len(OUTCOME_OFFSETS):
                db.execute("UPDATE public.ev_experiment_task SET state='exhausted',last_reason='outcome_request_budget_exhausted',updated_at=clock_timestamp() WHERE game_id=%s AND checkpoint='outcome'", (row["game_id"],))
                continue
            late = row["checkpoint"] == "late"
            own_reservation = row["late_reserved_bytes"] if late else 0
            if late:
                additional = late_storage_top_up(row["event"]["league"], own_reservation, claimed=False)
                if not checked_protected_runway:
                    from app.collection.odds_http import BudgetStop
                    from app.storage.acquisition_snapshot import ORDINARY_PAGE_LEASE

                    runway = late_storage_commitments(db, at=at, horizon=ORDINARY_PAGE_LEASE, include_holds=True)
                    try:
                        _storage_runway(db, runway["capacity_bytes"] + ordinary_page_runway())
                    except (ValueError, BudgetStop) as error:
                        if not records._retention_failure(error):
                            raise
                        db.execute("""UPDATE public.ev_experiment_task t SET last_reason=%s
                            WHERE checkpoint='late' AND state='pending' AND target_at<=%s AND deadline_at>=%s
                              AND last_reason IS DISTINCT FROM %s AND NOT EXISTS (
                                SELECT 1 FROM public.ev_experiment_task early
                                WHERE early.game_id=t.game_id AND early.checkpoint='early'
                                  AND early.state IN ('pending','claimed'))""", (str(error), at, at, str(error)))
                        break
                    checked_protected_runway = True
            else:
                if optional_usage is None:
                    optional_usage = records.retention_usage(db, protect_late=True, at=at)
                if optional_usage["total"] + optional_usage["reserved"] + MIN_CHECKPOINT_RUNWAY > records.TOTAL_BYTE_CAP:
                    db.execute("UPDATE public.ev_experiment_task SET state='refused',refusals=refusals+1,first_refused_at=COALESCE(first_refused_at,%s),last_refused_at=%s,last_reason=%s WHERE game_id=%s AND checkpoint=%s", (at,at,OUTCOME_CAPACITY_REFUSAL,row["game_id"],row["checkpoint"]))
                    continue
                additional = 0
            if late and additional:
                db.execute("UPDATE public.ev_experiment_game SET late_reserved_bytes=%s WHERE id=%s",
                           (own_reservation + additional, row["game_id"]))
            token = uuid4().hex
            db.execute("UPDATE public.ev_experiment_task SET state='claimed',token=%s,claimed_at=%s,attempts=attempts+1,updated_at=clock_timestamp() WHERE game_id=%s AND checkpoint=%s",
                       (token, at, row["game_id"], row["checkpoint"]))
            if row['policy_id'] not in policies:
                index = _closure(db, [row['policy_id']])
                policies[row['policy_id']] = _value(index[row['policy_id']], index)
            claimed.append(dict(game_id=row["game_id"], checkpoint=row["checkpoint"], token=token,
                policy_id=row['policy_id'], requested_scope=deepcopy(policies[row['policy_id']]['requested_scope']),
                schedule_id=row["schedule_id"], event=row["event"], target_at=clock(row["target_at"]),
                deadline_at=clock(row["deadline_at"]), requested_at=clock(at), attempt=row["attempts"]+1,
                outcome_slot_index=row["slot_index"],
                storage_reservation_bytes=own_reservation + additional if late else 0))
    return claimed


def defer_checkpoint(db, claim, *, at):
    """Release only an undispatched lower-priority claim on its exact token."""
    checkpoint = claim["checkpoint"]
    if checkpoint not in ("early", "outcome"):
        raise ValueError("experiment_defer_requires_non_late_claim")
    row = db.execute("""UPDATE public.ev_experiment_task SET state='pending',token=NULL,
        claimed_at=NULL,attempts=greatest(0,attempts-1),last_reason='protected_tminus10_capture_due',
        updated_at=clock_timestamp() WHERE game_id=%s AND checkpoint=%s
        AND state='claimed' AND token=%s AND schedule_id=%s AND deadline_at>=%s RETURNING game_id""",
        (claim["game_id"], checkpoint, claim["token"], claim["schedule_id"], at)).fetchone()
    if row:
        return dict(state="deferred", reason="protected_tminus10_capture_due", game_id=row["game_id"],
                    checkpoint=checkpoint)
    return fail_checkpoint(db, claim["game_id"], checkpoint, "experiment_authority_or_window_closed",
                           token=claim["token"], at=at)


def _task(db, game_id, checkpoint, token):
    task = db.execute("SELECT * FROM public.ev_experiment_task WHERE game_id=%s AND checkpoint=%s FOR UPDATE", (game_id, checkpoint)).fetchone()
    game = db.execute("SELECT * FROM public.ev_experiment_game WHERE id=%s FOR UPDATE", (game_id,)).fetchone()
    if not task or not game:
        raise ValueError("experiment_game_unknown")
    if task["state"] != "claimed" or not token or token != task["token"]:
        raise ValueError("experiment_task_not_claimed_or_superseded")
    if task["schedule_id"] != game["schedule_id"]:
        raise ValueError("experiment_schedule_changed")
    return task, game


def fail_checkpoint(db, game_id, checkpoint, reason, *, token=None, at=None, dispatched=False, details=None):
    at = at or utc()
    with db.transaction():
        _lock(db)
        try:
            task, game = _task(db, game_id, checkpoint, token)
        except ValueError as exc:
            if str(exc) not in ("experiment_task_not_claimed_or_superseded", "experiment_schedule_changed"):
                raise
            return dict(state="superseded", game_id=game_id, checkpoint=checkpoint, reason=str(reason)[:160])
        refused = records._retention_failure(ValueError(str(reason))) or reason in {
            'protected_original_entry_capacity', 'protected_original_byte_capacity', 'protected_original_disk_floor',
        }
        state = "refused" if refused else "missed"
        if checkpoint == 'outcome':
            from . import result_scope

            if exclusion := result_scope.reason(db, game):
                reason, state, refused = exclusion, 'excluded', False
        db.execute("""UPDATE public.ev_experiment_task SET state=%s,token=NULL,last_reason=%s,
            refusals=refusals+%s,first_refused_at=CASE WHEN %s THEN COALESCE(first_refused_at,%s) ELSE first_refused_at END,
            last_refused_at=CASE WHEN %s THEN %s ELSE last_refused_at END,updated_at=clock_timestamp()
            WHERE game_id=%s AND checkpoint=%s""",
            (state, str(reason)[:160], int(refused), refused, at, refused, at, game_id, checkpoint))
        if checkpoint == "late":
            db.execute("UPDATE public.ev_experiment_game SET late_reserved_bytes=0 WHERE id=%s", (game_id,))
        # Reserved counters remain writable when payload allowance is full.
        if checkpoint == "outcome" and state != 'excluded':
            _advance_outcome(db, task, game["event"], at, reason=str(reason)[:160])
        try:
            with db.transaction():
                identity, size = _write(db, "attempt", dict(reason=str(reason)[:160],
                    at=clock(at), dispatched=bool(dispatched), details=details,
                    schedule_id=game["schedule_id"], attempt=task["attempts"]), game_id=game_id,
                    checkpoint=checkpoint, committed=dispatched and checkpoint == "late")
                db.execute("UPDATE public.ev_experiment_game SET unique_payload_bytes=unique_payload_bytes+%s WHERE id=%s", (size, game_id))
        except Exception as exc:
            if not records._retention_failure(exc):
                raise
        return dict(state=state, reason=str(reason)[:160], game_id=game_id, checkpoint=checkpoint)


def _checkpoint_view(db, game, checkpoint, index=None):
    identity = game[checkpoint+"_id"]
    task = db.execute("SELECT * FROM public.ev_experiment_task WHERE game_id=%s AND checkpoint=%s", (game["id"], checkpoint)).fetchone()
    if not task and game["state"] == "paper_only":
        return dict(status="not_registered", reason="data_capture_not_registered",
                    actual_at=None, captured_at=None, persisted_at=None, snapshot=None)
    if not identity:
        return dict(status=task["state"], reason=task["last_reason"], target_at=clock(task["target_at"]),
                    window_start=clock(task["target_at"]), deadline_at=clock(task["deadline_at"]),
                    actual_at=None, captured_at=None, persisted_at=None, snapshot=None)
    index = index or _closure(db, [identity, *([game["baseline_correction_id"]] if game.get("baseline_correction_id") else [])])
    row = index[identity]
    value = _value(row, index)
    view = dict(value, id=identity, persisted_at=clock(row["recorded_at"]),
                actual_at=clock(row["recorded_at"]), captured_at=clock(row["recorded_at"]),
                target_at=value["target_at"], window_start=value["target_at"], deadline_at=value["deadline_at"])
    if checkpoint == "late" and value["schedule_id"] != game["schedule_id"]:
        view.update(status="superseded_by_reschedule", reason="rescheduled_late_target_changed",
                    current_target_at=clock(task["target_at"]), current_deadline_at=clock(task["deadline_at"]))
    return _corrected_view(view, checkpoint, game, index)


def _corrected_view(view, checkpoint, game, index):
    correction_id = game.get("baseline_correction_id")
    if not correction_id:
        return view
    correction_row = index.get(correction_id)
    if correction_row is None:
        raise ValueError("experiment_baseline_correction_missing")
    correction = _value(correction_row, index)
    if correction.get("correction_kind") != "first_actual_observation_role_alias":
        raise ValueError("experiment_baseline_correction_invalid")
    if view["id"] != correction["first_observation_id"]:
        return view
    result = dict(view, baseline_correction_id=correction_id,
        corrected_at=clock(correction_row["recorded_at"]), original_checkpoint=view["checkpoint"],
        correction_reason=correction["reason"])
    if checkpoint == "early":
        result.update(checkpoint="early", role="first_actual_observation_recovered_from_existing_checkpoint",
                      original_early_id=correction["original_early_id"])
    else:
        result.update(status="not_comparable_baseline_correction",
                      reason="same_actual_observation_is_early_baseline; no_distinct_valid_late_checkpoint")
    return result


def _comparison_value(db, game):
    from .ev_movement import compare_checkpoints
    roots = [game[key] for key in ("early_id", "late_id", "baseline_correction_id") if game.get(key)]
    index = _closure(db, roots)
    early = _checkpoint_view(db, game, "early", index)
    late = _checkpoint_view(db, game, "late", index)
    return compare_checkpoints(early, late)


def _write_comparison(db, game_id, value, *, committed=False):
    compact = dict(value)
    compact.pop("context", None)
    compact.pop("reference_context", None)
    compact.pop("main_line_links", None)
    identity, size = _write(db, "comparison", compact, game_id=game_id, committed=committed)
    db.execute("UPDATE public.ev_experiment_game SET comparison_id=%s,retained_cases=%s,unique_payload_bytes=unique_payload_bytes+%s,updated_at=clock_timestamp() WHERE id=%s",
               (identity, len(value["cases"]), size, game_id))


def _comparison(db, game, *, committed=False):
    value = _comparison_value(db, game)
    _write_comparison(db, game["id"], value, committed=committed)
    return value


def finish_pending_comparison(db, *, can_start):
    game = db.execute("""SELECT * FROM public.ev_experiment_game
        WHERE late_id IS NOT NULL AND comparison_id IS NULL
        ORDER BY updated_at,id LIMIT 1""").fetchone()
    if not game or not can_start():
        return None
    value = _comparison_value(db, game)
    with db.transaction():
        _lock(db)
        unchanged = db.execute("""SELECT 1 FROM public.ev_experiment_game
            WHERE id=%s AND schedule_id=%s AND late_id=%s
              AND early_id IS NOT DISTINCT FROM %s AND baseline_correction_id IS NOT DISTINCT FROM %s
              AND comparison_id IS NULL FOR UPDATE""", (game["id"], game["schedule_id"],
                game["late_id"], game["early_id"], game["baseline_correction_id"])).fetchone()
        if unchanged:
            _write_comparison(db, game["id"], value)
    return game["id"]


def correct_first_observation(db, game_id, *, reason, evidence_reference):
    """Append an explicit role correction using already persisted source facts.

    The referenced checkpoint retains its original receipt, knowledge and SQL
    persistence clocks. This correction is recorded now and never manufactures
    a pre-target baseline or a second observation from the same physical page.
    """
    if not isinstance(reason,str) or not 1 <= len(reason.encode()) <= 1024:
        raise ValueError("experiment_baseline_correction_reason")
    if not isinstance(evidence_reference,str) or not 1 <= len(evidence_reference.encode()) <= 2048:
        raise ValueError("experiment_baseline_correction_evidence")
    with db.transaction():
        _lock(db)
        game = db.execute("SELECT * FROM public.ev_experiment_game WHERE id=%s FOR UPDATE",(game_id,)).fetchone()
        if not game:
            raise ValueError("experiment_game_unknown")
        rows = list(db.execute("SELECT id FROM public.ev_experiment_record WHERE game_id=%s AND kind='checkpoint' ORDER BY recorded_at,id",(game_id,)))
        if not rows:
            raise ValueError("experiment_baseline_correction_no_observation")
        index = _closure(db,[row["id"] for row in rows])
        candidates = [(index[row["id"]],_value(index[row["id"]],index)) for row in rows]
        first, value = min(candidates,key=lambda pair:(stamp(pair[1]["received_at"]),
            stamp(pair[1]["known_at"]),pair[0]["recorded_at"],pair[0]["id"]))
        if first["game_id"] != game_id or value.get("status") != "captured" or stamp(value["known_at"]) > first["recorded_at"]:
            raise ValueError("experiment_baseline_correction_source_invalid")
        if game["early_id"] == first["id"]:
            return dict(state="unchanged",game_id=game_id,first_observation_id=first["id"],
                        baseline_correction_id=game.get("baseline_correction_id"))
        now = _dbclock(db)
        original_early_id = game["early_id"]
        correction = dict(correction_version="first-actual-observation-role-correction-1",
            correction_kind="first_actual_observation_role_alias", reason=reason,
            evidence_reference=evidence_reference, correction_requested_at=clock(now),
            original_early_id=original_early_id, first_observation_id=first["id"],
            original_late_id=game["late_id"], original_checkpoint=first["checkpoint"],
            first_received_at=value["received_at"], first_known_at=value["known_at"],
            first_persisted_at=clock(first["recorded_at"]),
            late_comparability="same_point_not_comparable" if game["late_id"] == first["id"] else "distinct_point_requires_original_timing_validation",
            historical_records="all_original_checkpoint_rows_and_clocks_preserved",
            provider_requests=0, new_measurement=False)
        identity, size = _write(db,"comparison",correction,game_id=game_id,checkpoint="baseline_correction")
        db.execute("""UPDATE public.ev_experiment_game SET early_id=%s,baseline_correction_id=%s,
            state='baseline_corrected',late_reserved_bytes=0,unique_payload_bytes=unique_payload_bytes+%s,
            updated_at=clock_timestamp() WHERE id=%s""",(first["id"],identity,size,game_id))
        db.execute("""UPDATE public.ev_experiment_task SET state='captured',result_id=%s,token=NULL,
            last_reason='first_actual_observation_role_corrected; see_baseline_correction',
            updated_at=clock_timestamp() WHERE game_id=%s AND checkpoint='early'""",(first["id"],game_id))
        if game["late_id"] == first["id"]:
            db.execute("""UPDATE public.ev_experiment_task SET state='missed',token=NULL,
                last_reason='first_actual_page_is_early_baseline; no_distinct_valid_late_checkpoint',
                updated_at=clock_timestamp() WHERE game_id=%s AND checkpoint='late'""",(game_id,))
        game = db.execute("SELECT * FROM public.ev_experiment_game WHERE id=%s",(game_id,)).fetchone()
        _comparison(db,game)
        return dict(state="corrected",game_id=game_id,id=identity,original_early_id=original_early_id,
            first_observation_id=first["id"], corrected_at=clock(_get(db,identity)["recorded_at"]),provider_requests=0)


def capture(db, game_id, checkpoint, snapshot, *, token=None, requested_at=None,
            received_at=None, known_at=None, scope=None, market_publication_bytes=0,
            snapshot_bytes=None, defer_comparison=False):
    if checkpoint not in ("early", "late"):
        raise ValueError("experiment_checkpoint_kind")
    checked_at = None
    try:
        with db.transaction():
            _lock(db)
            task, game = _task(db, game_id, checkpoint, token)
            checked_at = now = _dbclock(db)
            requested = stamp(requested_at or task["claimed_at"])
            received = stamp(received_at or snapshot["times"]["received_at"])
            known = stamp(known_at or snapshot["times"]["known_at"])
            if not requested <= received <= known <= now:
                raise ValueError("experiment_causal_clock_order")
            if checkpoint == "early" and game["early_id"]:
                raise ValueError("experiment_early_baseline_already_frozen")
            if checkpoint == "early" and not 0 < (stamp(game["event"]["starts_at"])-received).total_seconds() <= 86400:
                raise ValueError("experiment_early_outside_24h_window")
            if not task["target_at"] <= requested or now > task["deadline_at"]:
                raise ValueError("experiment_checkpoint_window_missed")
            source_start = stamp(game["event"]["starts_at"])
            kickoff = task["target_at"] + LATE_LEAD if checkpoint == "late" else source_start
            if checkpoint == "late" and _pregame_start(db, game["event"]) < kickoff:
                raise ValueError("experiment_checkpoint_window_missed")
            event = snapshot.get("event") or {}
            if (event.get("home"), event.get("away"), event.get("competition")) != (
                    game["event"]["home"], game["event"]["away"], game["event"]["league"]):
                raise ValueError("experiment_checkpoint_event_identity")
            if stamp(event["scheduled_start"]) != source_start:
                raise ValueError("experiment_schedule_changed")
            source = snapshot.get("source_event") or {}
            if source and source.get("event_id") != game["source_event_id"]:
                raise ValueError("experiment_checkpoint_event_identity")
            frozen = dict(snapshot)
            frozen["schedule"] = dict(id=game["schedule_id"], starts_at=game["event"]["starts_at"],
                target_at=clock(task["target_at"]), deadline_at=clock(task["deadline_at"]))
            if kickoff != source_start:
                frozen["schedule"]["pregame_starts_at"] = clock(kickoff)
            value = dict(status="captured", checkpoint=checkpoint, schedule_id=game["schedule_id"],
                target_at=clock(task["target_at"]), deadline_at=clock(task["deadline_at"]),
                requested_at=clock(requested), received_at=clock(received), known_at=clock(known),
                observed_at=clock(game["first_observed_at"]),
                experiment_first_observed_at=clock(game["first_observed_at"]),
                source_metadata_received_at=game["event"].get("source_metadata_received_at"),
                discovery_kind=game["event"].get("discovery_kind") or "policy_activation_existing_game",
                capture_lag_seconds=str((received-game["first_observed_at"]).total_seconds()),
                observation_to_capture_lag_seconds=str((known-game["first_observed_at"]).total_seconds()),
                seconds_to_start=str((kickoff-received).total_seconds()),
                scope=scope or snapshot.get("request_scope"), snapshot=frozen)
            if snapshot.get("fee_mode") is not None:
                value["fee_mode"] = deepcopy(snapshot["fee_mode"])
            if checkpoint == "late":
                # The late capture may consume its own reservation, while other
                # games' reserved reproduction space remains protected.
                db.execute("UPDATE public.ev_experiment_game SET late_reserved_bytes=0 WHERE id=%s", (game_id,))
            identity, size = _write(db, "checkpoint", value, game_id=game_id, checkpoint=checkpoint,
                reserve=market_publication_bytes, committed=checkpoint == "late",
                summary=dict(requested_at=clock(requested),received_at=clock(received),known_at=clock(known),
                    target_at=clock(task["target_at"]),deadline_at=clock(task["deadline_at"]),
                    coverage=deepcopy(snapshot.get("coverage") or {}),
                    **({"fee_mode":deepcopy(snapshot["fee_mode"])} if snapshot.get("fee_mode") is not None else {})))
            if checkpoint == "early":
                late_target = _pregame_start(db, game["event"]) - LATE_LEAD
                reserve = 0
                if known < late_target:
                    # The late transaction must retain both immutable research
                    # inputs and the inspectable Data publication.
                    paired_bytes = size + market_publication_bytes
                    reserve = max(late_checkpoint_bytes(game["event"]["league"]),
                                  paired_bytes + max(MIN_CHECKPOINT_RUNWAY, paired_bytes // 4))
                    _admit(db, market_publication_bytes, reserve=reserve)
                else:
                    db.execute("""UPDATE public.ev_experiment_task SET state='missed',token=NULL,
                        target_at=LEAST(target_at,%s),deadline_at=LEAST(deadline_at,%s),
                        last_reason=CASE WHEN last_reason='late_discovery_no_pre_target_baseline'
                            THEN last_reason ELSE 'early_baseline_after_target' END,updated_at=clock_timestamp()
                        WHERE game_id=%s AND checkpoint='late' AND state<>'captured'""",
                        (late_target, late_target + LATE_WINDOW, game_id))
                db.execute("UPDATE public.ev_experiment_game SET late_reserved_bytes=%s WHERE id=%s", (reserve,game_id))
            row = db.execute("SELECT recorded_at FROM public.ev_experiment_record WHERE id=%s",
                             (identity,)).fetchone()
            checked_at = _dbclock(db)
            if row["recorded_at"] > task["deadline_at"] or checked_at > task["deadline_at"]:
                raise ValueError("experiment_checkpoint_persistence_after_deadline")
            db.execute("UPDATE public.ev_experiment_game SET " + checkpoint + "_id=%s,unique_payload_bytes=unique_payload_bytes+%s,raw_checkpoint_bytes=raw_checkpoint_bytes+%s,updated_at=clock_timestamp() WHERE id=%s",
                       (identity, size, snapshot_bytes if snapshot_bytes is not None else len(encoded(snapshot)), game_id))
            db.execute("UPDATE public.ev_experiment_task SET state='captured',result_id=%s,token=NULL,last_reason=NULL,updated_at=clock_timestamp() WHERE game_id=%s AND checkpoint=%s",
                       (identity, game_id, checkpoint))
            if defer_comparison and checkpoint == "late":
                # Checkpoint and market evidence are complete now. A null
                # comparison pointer with a late capture lets the idle owner
                # rebuild the derived comparison after a crash or restart.
                db.execute("UPDATE public.ev_experiment_game SET comparison_id=NULL,retained_cases=0 WHERE id=%s",
                           (game_id,))
            else:
                game = db.execute("SELECT * FROM public.ev_experiment_game WHERE id=%s", (game_id,)).fetchone()
                _comparison(db, game, committed=checkpoint == "late")
            checked_at = _dbclock(db)
            if checked_at > task["deadline_at"]:
                raise ValueError("experiment_checkpoint_persistence_after_deadline")
            return dict(state="captured", id=identity, game_id=game_id, checkpoint=checkpoint,
                        recorded_at=clock(row["recorded_at"]), new_unique_payload_bytes=size)
    except Exception as exc:
        if not records._retention_failure(exc) and str(exc) not in (
                "experiment_checkpoint_window_missed", "experiment_checkpoint_persistence_after_deadline",
                "experiment_causal_clock_order"):
            raise
        return fail_checkpoint(db, game_id, checkpoint, str(exc), token=token, dispatched=True,
            details=dict(snapshot.get("acquisition") or {},
                         requested_at=clock(requested_at) if requested_at else None,
                         received_at=clock(received_at) if received_at else None,
                         known_at=clock(known_at) if known_at else None,
                         failure_checked_at=clock(checked_at) if checked_at else None))


def _result_updates(source, received, prior_value, league):
    from app.collection.sgo_game_results import TERMINAL_DISPUTES

    if prior_value is None:
        return True
    prior = prior_value['data']
    prior_source = prior.get('source_result') or {}
    if received < stamp(prior['observed_at']):
        return False
    if (not source['final'] and source.get('reason') not in TERMINAL_DISPUTES
            and (prior['final'] or prior_source.get('reason') in TERMINAL_DISPUTES)):
        return False
    signature = (bool(source['final']), source.get('reason'), source.get('home_score'), source.get('away_score'))
    prior_signature = (bool(prior['final']), prior_source.get('reason'), prior.get('home_score'), prior.get('away_score'))
    proof = source.get('nhl_scoring') if league == 'NHL' and source['final'] else None
    return signature != prior_signature or (proof is not None and proof != prior_source.get('nhl_scoring'))


def capture_outcome(db, game_id, observation, *, token=None, requested_at=None,
                    received_at=None, known_at=None, scope=None):
    try:
        with db.transaction():
            _lock(db)
            task, game = _task(db, game_id, "outcome", token)
            from . import result_scope

            # A completed dispatch may straddle Stop. Use the same exact
            # ticket scope as an ordinary receipt for the paid result only.
            if exclusion := result_scope.reason(db, game, verified='receipt'):
                db.execute("""UPDATE public.ev_experiment_task SET state='excluded',last_reason=%s,
                    token=NULL,claimed_at=NULL,updated_at=clock_timestamp()
                    WHERE game_id=%s AND checkpoint='outcome'""", (exclusion, game_id))
                return dict(state='excluded', reason=exclusion, game_id=game_id)
            now = _dbclock(db)
            source = observation or {}
            if (source.get("event_id"), source.get("home"), source.get("away"), source.get("league")) != (
                    game["source_event_id"], game["event"]["home"], game["event"]["away"], game["event"]["league"]):
                raise ValueError("experiment_outcome_identity")
            if stamp(source["starts_at"]) != stamp(game["event"]["starts_at"]):
                raise ValueError("experiment_outcome_schedule_changed")
            received = stamp(received_at or source["received_at"])
            known = stamp(known_at or source["knowledge_at"])
            if not received <= known <= now or received < stamp(game["event"]["starts_at"]):
                raise ValueError("experiment_outcome_clock_order")
            prior_id, prior = result_scope.retained_outcome_value(db, game['event'], game['outcome_id'])
            if not _result_updates(source, received, prior, game['event']['league']):
                reason = 'sporting_result_no_authoritative_change'
                _advance_outcome(db, task, game['event'], now, reason=reason)
                return dict(state='unchanged', reason=reason, id=prior_id, game_id=game_id)
            data = dict(source=source["source"], published_at=source.get("published_at"),
                observed_at=clock(received), final=source["final"],
                result=source.get("result") or ("completed" if source["final"] else "unresolved"),
                home_score=source.get("home_score"), away_score=source.get("away_score"),
                receipt_sha256=source.get("receipt_sha256"), source_result=source)
            identity, size = _write(db, "outcome", dict(data=data, known_at=clock(known),
                requested_at=clock(requested_at) if requested_at else None, scope=scope,
                schedule_id=game["schedule_id"], supersedes_id=game["outcome_id"]), game_id=game_id, checkpoint="outcome")
            db.execute("UPDATE public.ev_experiment_game SET outcome_id=%s,unique_payload_bytes=unique_payload_bytes+%s,updated_at=clock_timestamp() WHERE id=%s", (identity, size, game_id))
            db.execute("UPDATE public.ev_experiment_task SET result_id=%s WHERE game_id=%s AND checkpoint='outcome'", (identity, game_id))
            # A final may be corrected. Remaining bounded slots still observe
            # this same frozen ticket occurrence, without changing its budget.
            _advance_outcome(db, task, game["event"], now,
                             reason='sporting_result_correction_window' if source['final']
                             else source.get('reason') or 'sporting_result_not_final')
            return dict(state="final" if source["final"] else "not_final", id=identity, game_id=game_id)
    except Exception as exc:
        if not records._retention_failure(exc):
            raise
        return fail_checkpoint(db, game_id, "outcome", str(exc), token=token, dispatched=True)


def observe_outcomes(db, observations, *, at=None):
    """Retain finals and explicit terminal disputes from ordinary receipts."""
    from app.collection.sgo_game_results import TERMINAL_DISPUTES
    from . import result_scope

    at = at or utc()
    counts = dict(matched=0, unchanged=0, nonfinal=0, unmatched=0, invalid=0, refused=0)
    targets = result_scope.receipt_targets(db, [source for source in observations
        if source.get('final') or source.get('reason') in TERMINAL_DISPUTES])
    for source in observations:
        if not source.get("final") and source.get("reason") not in TERMINAL_DISPUTES:
            counts["nonfinal"] += 1
            continue
        target = result_scope.match(targets, source)
        if not target:
            counts['unmatched'] += 1
            continue
        game = db.execute("SELECT * FROM public.ev_experiment_game WHERE provider='sportsgameodds' AND source_event_id=%s", (source["event_id"],)).fetchone()
        if not game:
            counts["unmatched"] += 1
            continue
        received = stamp(source["received_at"])
        if not received <= stamp(source["knowledge_at"]) <= at:
            counts["invalid"] += 1
            continue
        try:
            with db.transaction():
                _lock(db)
                game = db.execute("SELECT * FROM public.ev_experiment_game WHERE id=%s FOR UPDATE", (game["id"],)).fetchone()
                # A later schedule may replace the working event. Results still
                # bind to the ticket's original provider occurrence, never to
                # the replacement merely because its provider ID was reused.
                event = target['event']
                start = stamp(event["starts_at"])
                if source.get("league") != event["league"] or stamp(source["starts_at"]) != start:
                    counts["unmatched"] += 1
                    continue
                if received < start and source.get("reason") != "sporting_result_cancelled":
                    counts["invalid"] += 1
                    continue
                if (source.get("home"), source.get("away")) != (event["home"], event["away"]):
                    source = dict(source, final=False, reason="sporting_result_canonical_role_mapping_changed")
                    source.pop("nhl_scoring", None)
                _, prior_value = result_scope.retained_outcome_value(db, event, game["outcome_id"])
                if not _result_updates(source, received, prior_value, event['league']):
                    counts['unchanged'] += 1
                    continue
                value = dict(data=dict(source=source["source"], published_at=source.get("published_at"),
                    observed_at=source["received_at"], final=bool(source["final"]),
                    result="completed" if source["final"] else "unresolved",
                    home_score=source.get("home_score"), away_score=source.get("away_score"),
                    receipt_sha256=source.get("receipt_sha256"), source_result=source),
                    known_at=source["knowledge_at"],
                    trigger="ordinary_final_receipt" if source["final"] else "ordinary_result_dispute",
                    schedule_id=target['schedule_id'], supersedes_id=game["outcome_id"])
                identity, size = _write(db, "outcome", value, game_id=game["id"], checkpoint="outcome")
                db.execute("UPDATE public.ev_experiment_game SET outcome_id=%s,unique_payload_bytes=unique_payload_bytes+%s,updated_at=clock_timestamp() WHERE id=%s", (identity,size,game["id"]))
                if source["final"]:
                    db.execute("""UPDATE public.ev_experiment_task SET result_id=%s,updated_at=clock_timestamp()
                        WHERE game_id=%s AND checkpoint='outcome' AND schedule_id IN (%s,%s)""",
                        (identity, game["id"], target['schedule_id'], game['schedule_id']
                         if result_scope.occurrence(game['event']) == result_scope.occurrence(event) else None))
                counts["matched"] += 1
        except Exception as exc:
            if not records._retention_failure(exc):
                raise
            with db.transaction():
                _lock(db)
                db.execute("UPDATE public.ev_experiment_task SET refusals=refusals+1,first_refused_at=COALESCE(first_refused_at,%s),last_refused_at=%s,last_reason=%s WHERE game_id=%s AND checkpoint='outcome'", (at,at,str(exc)[:160],game["id"]))
            counts["refused"] += 1
    return counts


def _game_summary(row, revision=None):
    event = row["event"]
    return dict(id=row["id"], revision=revision, title=event.get("title"), league=event["league"],
        starts_at=event["starts_at"], source_event_id=row["source_event_id"], event=event,
        state=row["state"], first_observed_at=clock(row["first_observed_at"]),
        early_id=row["early_id"], late_id=row["late_id"], outcome_id=row["outcome_id"],
        baseline_correction_id=row.get("baseline_correction_id"),
        retained_cases=row["retained_cases"], unique_payload_bytes=row["unique_payload_bytes"],
        raw_checkpoint_bytes=row["raw_checkpoint_bytes"], late_reserved_bytes=row["late_reserved_bytes"])


def _revision(db, row):
    tasks = list(db.execute("SELECT checkpoint,state,target_at,deadline_at,last_reason,result_id,attempts,refusals FROM public.ev_experiment_task WHERE game_id=%s ORDER BY checkpoint", (row["id"],)))
    return hashed(dict(policy=row["policy_id"], schedule=row["schedule_id"], early=row["early_id"],
        late=row["late_id"], outcome=row["outcome_id"], comparison=row["comparison_id"],
        baseline_correction=row.get("baseline_correction_id"),
        tasks=[{k:clock(v) if hasattr(v,"isoformat") else v for k,v in task.items()} for task in tasks]))


def status(db):
    accounting = db.execute("SELECT * FROM public.ev_experiment_accounting WHERE singleton").fetchone()
    usage = records.retention_usage(db)
    task_counts = db.execute("SELECT checkpoint,state,count(*) records,sum(refusals)::bigint refusals FROM public.ev_experiment_task GROUP BY checkpoint,state ORDER BY checkpoint,state").fetchall()
    # A non-null pair can still be the same recovered page, a superseded
    # schedule or an invalid order. Check only immutable checkpoint headers and
    # their small summaries; never unpack market snapshots for a status read.
    games = db.execute("""WITH checkpoint_pairs AS (
        SELECT g.unique_payload_bytes,g.late_reserved_bytes,
            (g.early_id<>g.late_id
             AND e.kind='checkpoint' AND l.kind='checkpoint'
             AND e.checkpoint='early' AND l.checkpoint='late'
             AND e.game_id=g.id AND l.game_id=g.id
             AND et.state='captured' AND lt.state='captured'
             AND et.result_id=g.early_id AND lt.result_id=g.late_id
             AND et.schedule_id=g.schedule_id AND lt.schedule_id=g.schedule_id
             AND NULLIF(e.payload#>>'{summary,target_at}','')::timestamptz=et.target_at
             AND NULLIF(e.payload#>>'{summary,deadline_at}','')::timestamptz=et.deadline_at
             AND NULLIF(l.payload#>>'{summary,target_at}','')::timestamptz=lt.target_at
             AND NULLIF(l.payload#>>'{summary,deadline_at}','')::timestamptz=lt.deadline_at
             AND NULLIF(e.payload#>>'{summary,received_at}','')::timestamptz<=NULLIF(e.payload#>>'{summary,known_at}','')::timestamptz
             AND NULLIF(l.payload#>>'{summary,received_at}','')::timestamptz<=NULLIF(l.payload#>>'{summary,known_at}','')::timestamptz
             AND NULLIF(e.payload#>>'{summary,known_at}','')::timestamptz<NULLIF(l.payload#>>'{summary,known_at}','')::timestamptz
             AND NULLIF(e.payload#>>'{summary,known_at}','')::timestamptz<lt.target_at
             AND NULLIF(e.payload#>>'{summary,known_at}','')::timestamptz<=e.recorded_at
             AND NULLIF(l.payload#>>'{summary,known_at}','')::timestamptz<=l.recorded_at
             AND NULLIF(l.payload#>>'{summary,received_at}','')::timestamptz>=lt.target_at
             AND e.recorded_at<l.recorded_at
             AND e.recorded_at<=et.deadline_at AND l.recorded_at<=lt.deadline_at) valid_pair
        FROM public.ev_experiment_game g
        LEFT JOIN public.ev_experiment_task et ON et.game_id=g.id AND et.checkpoint='early'
        LEFT JOIN public.ev_experiment_task lt ON lt.game_id=g.id AND lt.checkpoint='late'
        LEFT JOIN public.ev_experiment_record e ON e.id=g.early_id
        LEFT JOIN public.ev_experiment_record l ON l.id=g.late_id
        WHERE g.state<>'paper_only'
    ) SELECT count(*) n,count(*) FILTER(WHERE valid_pair) complete,
        COALESCE(sum(unique_payload_bytes),0) bytes,
        COALESCE(sum(late_reserved_bytes),0) late_reserved,
        COALESCE(avg(unique_payload_bytes) FILTER(WHERE valid_pair),0) mean_complete_bytes
        FROM checkpoint_pairs""").fetchone()
    remaining = max(0, records.TOTAL_BYTE_CAP-usage["total"]-usage["reserved"])
    mean = int(games["mean_complete_bytes"]) if games["complete"] else None
    return dict(version=VERSION, activated=bool(accounting["policy_id"]), activated_at=clock(accounting["activated_at"]) if accounting["activated_at"] else None,
        policy_id=accounting["policy_id"], games=games["n"], active_games=_active_game_count(db, utc()),
        complete_checkpoint_games=games["complete"],
        tasks=[dict(row) for row in task_counts], discovery_refusals=accounting["discovery_refusals"],
        last_refusal=accounting["last_reason"], storage=dict(byte_cap=records.TOTAL_BYTE_CAP,
            retained_bytes=usage["total"], allocated_bytes=usage["total"]+usage["reserved"],
            experiment_payload_bytes=usage["experiment_bytes"],
            metadata_allocation_bytes=usage["experiment_metadata_bytes"]+usage["experiment_metadata_reserved_bytes"],
            metadata_retained_bytes=usage["experiment_metadata_bytes"],
            metadata_reserved_bytes=usage["experiment_metadata_reserved_bytes"],
            experiment_reserved_bytes=usage["experiment_reserved_bytes"],
            late_reserved_bytes=int(games["late_reserved"]),
            remaining_bytes=remaining, mean_complete_game_payload_bytes=mean,
            estimated_remaining_games=remaining//(mean+GAME_METADATA_BYTES) if mean else None,
            runway_scope="measured completed-game incremental payloads; shared-input order and future scope can differ; not operating-day guarantee",
            max_games=MAX_ACTIVE_GAMES, no_automatic_eviction=True), provider_requests=0)


def _policy(db):
    row = db.execute("SELECT policy_id FROM public.ev_experiment_accounting WHERE singleton").fetchone()
    if not row["policy_id"]:
        return None
    index = _closure(db, [row["policy_id"]])
    return dict(_value(index[row["policy_id"]], index), id=row["policy_id"])


def catalog(db, *, include_context=False, outcomes_only=False, limit=50, offset=0, filters=None):
    limit = max(1, min(100, int(limit)))
    offset = max(0, int(offset))
    predicates = ["outcome_id IS NOT NULL"] if outcomes_only else ["state<>'paper_only'"]
    if not (outcomes_only or include_context):
        predicates.append("retained_cases>0")
    filters = filters or {}
    values = []
    for key, column in (('sport', "event->>'league'"), ('provider', 'provider'),
                        ('event_id', 'source_event_id'), ('tracked_game', 'id')):
        if filters.get(key):
            predicates.append(column + '=%s')
            values.append(filters[key])
    if filters.get('date'):
        predicates.append("((event->>'starts_at')::timestamptz AT TIME ZONE 'America/New_York')::date=%s::date")
        values.append(filters['date'])
    if filters.get('search'):
        predicates.append("(strpos(lower(event->>'title'), lower(%s))>0 OR strpos(lower(source_event_id), lower(%s))>0)")
        values.extend([filters['search']] * 2)
    predicate = ' AND '.join(predicates)
    total = db.execute("SELECT count(*) n FROM public.ev_experiment_game WHERE " + predicate, values).fetchone()["n"]
    rows = list(db.execute("SELECT * FROM public.ev_experiment_game WHERE " + predicate +
        " ORDER BY first_observed_at DESC,id LIMIT %s OFFSET %s", (*values, limit, offset)))
    if outcomes_only:
        return dict(games=[_game_summary(row, _revision(db, row)) for row in rows],
            total_games=total, offset=offset, limit=limit, next_offset=offset+limit if offset+limit<total else None,
            provider_requests=0)
    index = _closure(db, [row["comparison_id"] for row in rows if row["comparison_id"]])
    checkpoints = {row["id"]:row for row in db.execute(
        "SELECT id,recorded_at,payload->'summary' summary FROM public.ev_experiment_record WHERE id=ANY(%s)",
        ([row[key] for row in rows for key in ("early_id","late_id") if row[key]],))}
    games, cases = [], []
    for row in rows:
        revision = _revision(db, row)
        game = _game_summary(row, revision)
        comparison = _value(index[row["comparison_id"]], index) if row["comparison_id"] else dict(cases=[], counts={})
        game["case_counts"] = comparison.get("counts", {})
        tasks = list(db.execute("SELECT checkpoint,state,target_at,deadline_at,last_reason FROM public.ev_experiment_task WHERE game_id=%s ORDER BY checkpoint", (row["id"],)))
        game["checkpoints"] = {r["checkpoint"]: {k:clock(v) if hasattr(v,"isoformat") else v for k,v in r.items()} for r in tasks}
        game["late_target"] = game["checkpoints"]["late"]["target_at"]
        for label in ("early","late"):
            checkpoint = checkpoints.get(row[label+"_id"])
            game[label+"_at"] = clock(checkpoint["recorded_at"]) if checkpoint else None
            game[label+"_coverage"] = (checkpoint["summary"] or {}).get("coverage") if checkpoint else None
        game["coverage"] = dict(early=game["early_coverage"],late=game["late_coverage"])
        games.append(game)
        cases += [dict(case, game_id=row["id"], game_revision=revision, title=game["title"], league=game["league"])
                  for case in comparison["cases"]]
    policy = _policy(db)
    state = status(db)
    return dict(policy=policy, scheduling_transition=policy.get("scheduling_transition") if policy else None,
        status=state, storage=state["storage"], games=games, cases=cases, total_games=total,
        offset=offset, limit=limit, next_offset=offset+limit if offset+limit<total else None,
        include_context=include_context, provider_requests=0)


def detail(db, game_id, *, revision=None):
    from .ev_movement import compare_checkpoints, fee_refusals, score_comparison
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        game = db.execute("SELECT * FROM public.ev_experiment_game WHERE id=%s", (game_id,)).fetchone()
        if not game:
            raise ValueError("experiment_game_unknown")
        current = _revision(db, game)
        if revision and revision != current:
            raise ValueError("experiment_revision_changed")
        roots = [game[k] for k in ("policy_id", "schedule_id", "early_id", "late_id", "outcome_id", "baseline_correction_id") if game.get(k)]
        index = _closure(db, roots)
        early = _checkpoint_view(db, game, "early", index)
        late = _checkpoint_view(db, game, "late", index)
        comparison = compare_checkpoints(early, late)
        outcome = _value(index[game["outcome_id"]], index) if game["outcome_id"] else None
        correction = None
        rejected_early = None
        if game.get("baseline_correction_id"):
            correction_row = index[game["baseline_correction_id"]]
            correction = dict(_value(correction_row,index),id=correction_row["id"],corrected_at=clock(correction_row["recorded_at"]))
            if correction["original_early_id"]:
                rejected_index = _closure(db,[correction["original_early_id"]])
                rejected_row = rejected_index[correction["original_early_id"]]
                rejected_early = dict(_value(rejected_row,rejected_index),id=rejected_row["id"],
                    persisted_at=clock(rejected_row["recorded_at"]),status="invalid_early_role",
                    reason="later_actual_page_was_previously_assigned_early_role; original_preserved")
        history = list(db.execute("SELECT id FROM public.ev_experiment_record WHERE game_id=%s AND kind IN ('schedule','outcome') ORDER BY recorded_at,id", (game_id,)))
        history_index = _closure(db, [row["id"] for row in history])
        tasks = list(db.execute("SELECT * FROM public.ev_experiment_task WHERE game_id=%s ORDER BY checkpoint", (game_id,)))
        captures = dict(early=early, late=late)
        checkpoint_status = []
        for task in tasks:
            status_row = {k:clock(v) if hasattr(v,"isoformat") else v for k,v in task.items() if k != "token"}
            if view := captures.get(task["checkpoint"]):
                status_row["fee_refusals"] = fee_refusals((view.get("snapshot") or {}).get("offers", []))
            checkpoint_status.append(status_row)
        return dict(game=_game_summary(game, current), revision=current, policy=_value(index[game["policy_id"]], index),
            early=early, late=late, **comparison, outcomes=[dict(_value(history_index[r["id"]], history_index), id=r["id"],
                persisted_at=clock(history_index[r["id"]]["recorded_at"])) for r in history if history_index[r["id"]]["kind"] == "outcome"],
            schedule_history=[dict(_value(history_index[r["id"]], history_index), id=r["id"]) for r in history if history_index[r["id"]]["kind"] == "schedule"],
            quality=score_comparison(comparison, outcome), retention=status(db),
            baseline_correction=correction, later_observation_context=rejected_early,
            checkpoint_status=checkpoint_status,
            provider_requests=0)


def export_game(db, game_id, *, revision=None):
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        game = db.execute("SELECT * FROM public.ev_experiment_game WHERE id=%s", (game_id,)).fetchone()
        if not game:
            raise ValueError("experiment_game_unknown")
        current = _revision(db, game)
        if revision and current != revision:
            raise ValueError("experiment_revision_changed")
        roots = [row["id"] for row in db.execute("SELECT id FROM public.ev_experiment_record WHERE game_id=%s OR id=%s ORDER BY recorded_at,id", (game_id, game["policy_id"]))]
        index = _closure(db, roots)
        exported = [{k:clock(v) if hasattr(v,"isoformat") else v for k,v in row.items()} for row in index.values()]
        task_rows = list(db.execute("SELECT * FROM public.ev_experiment_task WHERE game_id=%s ORDER BY checkpoint", (game_id,)))
        body = dict(schema="predict-ev-checkpoint-export-1", version=VERSION, game=_game_summary(game, current),
            revision=current, exported_at=clock(utc()), root_ids=roots, records=exported,
            tasks=[{k:clock(v) if hasattr(v,"isoformat") else v for k,v in row.items() if k != "token"} for row in task_rows],
            retention=status(db), completeness="all_retained_game_revisions_and_shared_reproduction_dependencies; no_truncation",
            provider_requests=0)
        result = dict(body, manifest=dict(bundle_sha256=hashed(body), record_count=len(exported),
            payload_bytes=sum(row["payload_bytes"] for row in exported),
            records_by_kind=dict(Counter(row["kind"] for row in exported)),
            hash_scope="canonical JSON; all top-level fields except manifest",
            byte_cap=records.EVIDENCE_RESPONSE_BYTE_CAP))
        if len(encoded(result)) > result["manifest"]["byte_cap"]:
            raise ValueError("experiment_export_capacity")
        return result


def reproduce_export(bundle):
    """Verify every dependency and both checkpoints with no database or network."""
    from .ev_movement import compare_checkpoints, reproduce_checkpoint, score_comparison
    if bundle.get("schema") != "predict-ev-checkpoint-export-1" or hashed({k:v for k,v in bundle.items() if k != "manifest"}) != bundle["manifest"]["bundle_sha256"]:
        raise ValueError("experiment_export_integrity")
    index = {row["id"]: row for row in bundle["records"]}
    if len(index) != len(bundle["records"]) or len(index) != bundle["manifest"]["record_count"]:
        raise ValueError("experiment_export_integrity")
    for row in index.values():
        if hashed(row["payload"]) != row["id"] or len(encoded(row["payload"])) != row["payload_bytes"] or references(row["payload"]) != set(row["refs"]):
            raise ValueError("experiment_export_integrity")
        if any(key not in index for key in row["refs"]):
            raise ValueError("experiment_blob_missing")
    game = bundle["game"]
    checkpoints, checks = {}, {}
    correction_id = game.get("baseline_correction_id")
    if correction_id:
        if correction_id not in index:
            raise ValueError("experiment_baseline_correction_missing")
        correction = _value(index[correction_id],index)
        for key in ("first_observation_id","original_early_id","original_late_id"):
            source_id = correction.get(key)
            if source_id and (source_id not in index or index[source_id]["kind"] != "checkpoint"
                              or index[source_id]["game_id"] != game["id"]):
                raise ValueError("experiment_baseline_correction_source_invalid")
        if game["early_id"] != correction["first_observation_id"]:
            raise ValueError("experiment_baseline_correction_invalid")
    history_checks = {}
    for row in index.values():
        if row["kind"] == "checkpoint":
            value = _value(row,index)
            if stamp(row["recorded_at"]) > stamp(value["deadline_at"]) or stamp(value["known_at"]) > stamp(row["recorded_at"]):
                raise ValueError("experiment_checkpoint_persistence_after_deadline")
            history_checks[row["id"]] = reproduce_checkpoint(value["snapshot"])
    for name in ("early", "late"):
        identity = game[name+"_id"]
        if identity:
            row = index[identity]
            value = _value(row, index)
            if stamp(row["recorded_at"]) > stamp(value["deadline_at"]) or stamp(value["known_at"]) > stamp(row["recorded_at"]):
                raise ValueError("experiment_checkpoint_persistence_after_deadline")
            view = _corrected_view(dict(value,id=identity,persisted_at=row["recorded_at"]),name,game,index)
            if view["status"] == "captured":
                checks[name] = history_checks[identity]
            checkpoints[name] = view
        else:
            checkpoints[name] = None
    comparison = compare_checkpoints(checkpoints["early"], checkpoints["late"])
    outcome = _value(index[game["outcome_id"]], index) if game["outcome_id"] else None
    result = dict(version=VERSION, records=len(index), checkpoints=checks, counts=comparison["counts"],
                checkpoint_history_reproduced=len(history_checks),
                baseline_correction_id=correction_id,
                quality=score_comparison(comparison, outcome), provider_requests=0)
    if "fee_modes" in comparison:
        result.update(fee_modes=comparison["fee_modes"], fee_modes_differ=comparison["fee_modes_differ"])
    return result
