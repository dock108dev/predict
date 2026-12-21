"""Optional study evidence for the historical Captures view only."""

import psycopg


_TRAILS = '''WITH recent_pulls AS MATERIALIZED (
    SELECT pull_id,started_order,details->>'checkpoint' AS checkpoint,
        details#>>'{checkpoint_identity,id}' AS checkpoint_id
    FROM public.market_pull ORDER BY started_order DESC LIMIT %s
), early_pulls AS (
    SELECT DISTINCT ON (checkpoint_id) checkpoint_id,pull_id FROM recent_pulls
    WHERE checkpoint='early' AND checkpoint_id IS NOT NULL
    ORDER BY checkpoint_id,started_order DESC
)
SELECT g.source_event_id AS event_id,g.id AS checkpoint_game_id,
    jsonb_build_object(
        'first_seen',jsonb_build_object('state',e.state,'reason',e.last_reason,
            'target_at',g.first_observed_at,'received_at',er.payload#>>'{summary,received_at}',
            'pull_id',ep.pull_id),
        't_minus_10',jsonb_build_object('state',l.state,'reason',l.last_reason,
            'target_at',l.target_at,'received_at',lr.payload#>>'{summary,received_at}',
            'pull_id',c.pull_id,'commit_verified',c.commit_observed_at<=c.deadline_at)
    ) AS checkpoints
FROM public.ev_experiment_game g
LEFT JOIN public.ev_experiment_task e ON e.game_id=g.id AND e.checkpoint='early'
LEFT JOIN public.ev_experiment_task l ON l.game_id=g.id AND l.checkpoint='late' AND l.schedule_id=g.schedule_id
LEFT JOIN public.ev_experiment_record er ON er.id=g.early_id AND er.id=e.result_id AND e.state='captured'
LEFT JOIN public.ev_experiment_record lr ON lr.id=g.late_id AND lr.id=l.result_id AND l.state='captured'
    AND lr.id IS DISTINCT FROM er.id
LEFT JOIN early_pulls ep ON ep.checkpoint_id=er.id
LEFT JOIN public.ev_experiment_checkpoint_commit c ON c.checkpoint_id=lr.id AND c.schedule_id=l.schedule_id
WHERE g.provider='sportsgameodds' AND g.source_event_id=ANY(%s)'''


def capture_trails(db, event_ids, pull_limit):
    # Use the price snapshot, but never queue behind study maintenance. A
    # savepoint keeps the underlying read usable when evidence is unavailable.
    try:
        with db.transaction():
            db.execute('''LOCK TABLE public.ev_experiment_game, public.ev_experiment_task,
                public.ev_experiment_record, public.ev_experiment_checkpoint_commit
                IN ACCESS SHARE MODE NOWAIT''')
            rows = db.execute(_TRAILS, (pull_limit, event_ids)).fetchall()
    except (psycopg.errors.LockNotAvailable, psycopg.errors.UndefinedTable,
            psycopg.errors.InsufficientPrivilege, psycopg.errors.QueryCanceled):
        return None
    return {row['event_id']: row for row in rows}
