# Why an exchange check stopped

In Experiments, choose a run and open **Results → Exchange requests**. Start
with the number of direct refusals. Then look at how many checks had to wait
and how many first full-size picks were affected. Use **Observations → Inspect**
to see what happened to one check. Times in the screen are Eastern. The CSV
retains offsets.

For example, Predict can receive a Kalshi order book with HTTP 200. Before the
market listing starts, a Dashboard request can receive HTTP 429. The study
keeps the successful book, reports a local cooldown for the listing and links
the Dashboard receipt. It sent one request. It recorded zero direct refusals.

## Reading the evidence

- `verification_requests` and `execution_requests` contain the actual requests
  for each phase. An empty array means no request was sent. A blank field means
  unavailable evidence. A linked `cooldown_*` or `execution_cooldown_*` receipt
  identifies the request that holds the pause, which can belong to another caller.
- A distinct direct refusal counts once per exchange and receipt in the selected
  observations. Older sends without receipt IDs use the endpoint and send time.
  Waits count checks. First full-size picks use the paper ledger for paper runs.
  Earlier studies reconstruct them by observation order and exact exchange, game,
  period, market, side and rational line before filtering. They never become fills.
- A legacy rate limit with only successful sends or an explicitly empty list
  indicates a pause. Without an attempt list the cause stays unknown. A sportsbook
  refusal stays in the separate sportsbook result.
- For each phase the budget fields record the check time, reset time, remaining
  requests, remaining bytes before reservations, bytes reserved by active reads,
  requested body allowance and protected amounts for routine collection. The
  binding limits can include both requests and bytes. No guard was raised.
- The collector heartbeat under `background_work.progress.dashboard_depth`
  counts sends and 429 responses per caller and endpoint in `kalshi_requests`
  and `pmus_requests`. `last_cooldowns` tracks the effective pause origin
  separately from the latest HTTP status. `last_read_failures` retains one
  recent ordinary or checkpoint failure per venue, caller and endpoint.
  These bounded snapshots can miss intervening details and reset on restart.
  The observation and paper journals hold durable check evidence.

## Closed availability study replay

The December 22–23 closed study yielded 1,504 observations. Read-only replay
of its saved request lists produced these counts, separate from the later
production watch and active paper experiment.

| Exchange | Observations | Distinct direct 429s | Checks paused | Paused after one success | Unknown pause origin | First picks affected / total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Kalshi | 739 | 0 | 55 | 12 | 55 | 6 / 77 |
| Polymarket US | 765 | 26 | 541 | 22 | 523 | 34 / 64 |

Affected here means a direct refusal or an inherited pause. Another 20 Kalshi
checks hit a local budget before dispatch. Historical evidence cannot resolve
which allowance bound. These results cannot establish current provider rates.

For disposable regression tests, run the
[worker cases](../../integration_tests/test_availability_worker.py) and
[browser flow](../../browser_tests/test_availability_study.py) with the
[PostgreSQL runner](../../scripts/ci/postgres.py). The
[report tests](../../tests/test_availability_report.py) also cover missing
evidence, request deduplication and a budget window rollover offline.
