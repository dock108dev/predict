-- Pass psql -v since=... -v until=... with explicit time zones.
-- Member observations can share a paid request. Never total charges here.
BEGIN READ ONLY;
SET LOCAL statement_timeout = '15s';
WITH checks AS (
    SELECT (committed_at AT TIME ZONE 'America/New_York')::date AS operating_day,
           original #>> '{row,league}' AS league, disposition,
           result #>> '{sportsbook,reason}' AS reason,
           result #>> '{sportsbook,request_id}' AS attempt,
           result #>> '{sportsbook,status}' AS status,
           result #>> '{sportsbook,timely}' AS timely,
           result #>> '{sportsbook,http_status}' AS http_status
    FROM public.availability_observation
    WHERE committed_at >= :'since'::timestamptz AND committed_at < :'until'::timestamptz
), classified AS (
    SELECT *,
      CASE
        WHEN http_status = '429' OR reason = 'sgo_provider_interval_limit' THEN 'provider_limit'
        WHEN reason IN ('sgo_account_request_limit', 'sgo_account_object_allowance',
                        'sgo_provider_rate_limited') THEN 'rate_or_account_guard'
        WHEN reason IN ('sgo_ordinary_busy','sgo_checkpoint_due','sgo_request_in_flight') THEN 'contention'
        WHEN reason IN ('operational_object_budget','sgo_verification_cycle_budget',
                        'sgo_verification_daily_budget','sgo_ordinary_daily_planning_limit',
                        'sgo_ordinary_account_planning_limit','sgo_request_headroom',
                        'sgo_protected_checkpoint_headroom') THEN 'local_budget'
        WHEN reason = 'sgo_account_reservation_pending' THEN 'reservation'
        WHEN status IS NULL AND reason IS NULL THEN 'no_recorded_check'
        ELSE 'other'
      END AS cause
    FROM checks
)
SELECT operating_day, league, cause, reason, status, timely, disposition,
       count(*) AS observations, count(DISTINCT attempt) AS distinct_requests_within_group
FROM classified
GROUP BY 1,2,3,4,5,6,7
ORDER BY 1,2,3,4,5,6,7;
ROLLBACK;
