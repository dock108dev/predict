# When a paper pick cannot get a sportsbook price

A busy reader can mean regular work is due within the next five seconds even while the reader looks idle. Each group of first attempts for one event shares a request. Each member keeps its own deadline. The reader still declines a busy group immediately.

## Collect evidence

1. Read the saved observation result. The field `sportsbook.reader_gate` includes the exact check time, group and member deadlines, milliseconds remaining, the reason and all overlapping flags. Scheduled times identify the two kinds of work due. A recheck excludes the request's own lock and in-flight page.
2. During a watch, retain `worker_health.diagnostics.availability_reader_traces` from the collector heartbeat. Join by `trace_id` and check the decision timestamp. Each group has one trace. Keep one observation per member even if repeated heartbeats contain the same trace. An example read-only projection is

   ```sql
   SELECT id, result #> '{sportsbook,reader_gate}' AS gate,
          result #> '{exchange,timely}' AS timely,
          result #>> '{exchange,disposition}' AS disposition
   FROM public.availability_observation
   WHERE run_id = $1 AND result #> '{sportsbook,reader_gate}' IS NOT NULL
   ORDER BY id;
   ```

3. `first_clear_at` is the first sampled time when ordinary work, protected checkpoints, the lock, worker readiness and source controls all permit trying the reader. Sampling runs about every 50 ms until the group deadline, for at most five seconds. Check `max_gap_ms` and `samples`. Short openings can go unseen. Sixteen observers can run concurrently and only the last sixteen completions stay in runtime status. A restart, a missed heartbeat or `observation=capacity` can leave a gap. Never turn a missing trace into an assumed opening.
4. This observer cannot send requests, acquire a reader slot, check provider account usage or change a decision. A sampled opening still requires live run permissions, quotas, ledger admission, matching fresh odds, sufficient exchange depth and a separate execution read.

## Compare a proposed wait offline

Pass a JSON object with three arrays to `python -m scripts.replay_availability_reader trace.json --cost-ms 2113`.

* `members` contains one result per refused observation. Keep `sportsbook.reader_gate` and `exchange` with its boolean `timely` and `disposition`.
* `traces` contains the matching runtime traces. A missing opening remains unknown.
* `requests` contains all regular and study requests during the watch and a 15-minute margin on both sides. Each entry includes `lane`, `start`, `end`, `reserved_at`, `charged` and `reserved`. Use ISO timestamps with time zone. The study lane is `availability`. Use the full occupied interval when known. HTTP times alone can understate contention. Use null for unknown end times or charges. Unknown charges consume their reserved credits in this model.

Try measured short, median and slow claim-to-last-save times. The replay declines overlapping starts, competing candidate windows and additions that would displace later study credits. Delay avoided assumes the reader would be occupied through the last save. A conflict counts per proposed request. An on-time exchange pass is the upper bound on additional checks that could matter. Whether the fresh sportsbook prices would still meet the threshold stays unknown.
