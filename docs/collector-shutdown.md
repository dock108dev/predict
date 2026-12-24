# Collector shutdown and recovery

The collector owns two runtime locks, one local and one in PostgreSQL. A fresh heartbeat only proves liveness. Check dispatch, the owner's Stop and source pauses, source clocks and held work before treating a replacement as operational.

## Shutdown sequence

1. [DataRuntime](../app/collection/data_runtime.py) withdraws dispatch and arms the process deadline. It cancels scheduled jobs, closes the loop monitor and joins the fee, daily, heartbeat, command and memory owners. A signal during startup or an exception can leave only some owners initialized.
2. The runtime records `stopping` when possible. [CurrentService](../app/collection/current_service.py) revokes ingress and drains workers, clients and admitted writes. The existing longer storage-maintenance drain still applies.
3. [PregameOwner](../app/collection/pregame_owner.py) detaches its wake and closes depth consumers before the two shared clients. It attempts the final receipt flush even on transport failure, then closes experiment and research workers and joins recovery. A retry checks for receipts that arrived late. A failed diagnostic write leaves a counted gap. Do not infer missing prices from a failed audit write.
4. The runtime closes storage and accounting and releases both runtime locks before reporting a clean stop. A delayed terminal report checks the runtime identity, start time and process ID inside the same transaction as the write so it cannot overwrite a replacement. An unresolved live owner or failed drain keeps the runtime locks until a confirmed retry or process exit. A failed status write can leave an older snapshot visible. Check heartbeat age, process exit and lock ownership. Only a clean drain permits a planned restart.

[Cleanup](../app/collection/shutdown.py) keeps pending tasks so a second close joins a timed-out operation instead of starting another. It uses the existing cleanup allowance for individual waits. Source and board owners apply their own component drains. The process deadline of 105 seconds bounds the whole shutdown, including executor joins, inside [Compose's two-minute grace period](../deploy/compose.yml). A blocked event loop can still force an unsuccessful exit. Earlier attempts may consume the deadline before later steps run.

## If the collector fails to stop

- Inspect the collector log for the operation, exception class and frame locations. `collector_cleanup_incomplete` records the last completed step, outstanding timed-out steps and failure count. The last completed step can follow the original failure. Check earlier log lines in the same shutdown. `data_runtime_shutdown_timeout` names the phase active at forced exit.
- For an explicit Stop with unresolved cleanup, confirm dispatch is off and retry **Stop** to obtain acknowledgment from the same live owner. After process termination, verify the supervisor has a single replacement and compare its runtime identity, fresh heartbeat, dispatch and pauses with the retained choices. Never break a lock, start a competing collector, clear a hold or replay an uncertain paid operation.
- Compare pending reservations, receipts, archive gaps and provider clocks across the interruption. Record worker downtime separately from data gaps. Investigate unresolved status, repeated exits or a stale source before any further replacement. Follow [collection ownership and recovery](hetzner.md#collection-ownership-and-recovery).

Exercise failures only in isolation. Run `.venv/bin/python -m pytest tests/test_data_runtime_unit.py` and use the [disposable PostgreSQL harness](development.md#focused-checks) for `tests/test_storage_maintenance_sql.py::StorageMaintenanceSQL::test_stalled_collector_exits_with_ownership_and_supervisor_recovers_pressure`.
