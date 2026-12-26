"""Deterministic scheduling for the registered SQL lane, independent of runner state."""

from collections import Counter
import json
from pathlib import Path

from lane_targets import REGISTERED_SQL

# Do not share a cluster. Maintenance can remove acquisition's sportsbook trail.
SEPARATE = {
    "tests/test_storage_maintenance_sql.py",
    "tests/test_experiment_acquisition_sql.py",
}


def partition(targets, seconds, count):
    """Pack whole targets longest first, then restore registry order within jobs."""
    if not 1 <= count <= len(targets) or len(targets) != len(set(targets)):
        raise ValueError("Invalid shard count or duplicate SQL target")
    # Missing timings never remove a new target. Use the recovery lane's default.
    weights = {target: seconds.get(target, 10) for target in targets}
    if any(type(value) is not int or value < 1 for value in weights.values()):
        raise ValueError("Expected positive integer SQL seconds")
    loads = [0] * count
    owners = {}
    reserved = {}
    for target in sorted(targets, key=weights.__getitem__, reverse=True):
        module = target.partition("::")[0]
        if module in SEPARATE and count > 1:
            if module not in reserved:
                eligible = (i for i in range(count) if i not in reserved.values())
                reserved[module] = min(eligible, key=loads.__getitem__)
            index = reserved[module]
        else:
            index = loads.index(min(loads))
        owners[target] = index
        loads[index] += weights[target]
    shards = [[] for _ in loads]
    for target in targets:
        shards[owners[target]].append(target)
    return shards


def registered_shards():
    # Frozen, reviewed medians. See docs/engineering/actions-performance.md.
    seconds = json.loads(Path(__file__).with_name("sql-seconds.json").read_text())
    shards = partition(REGISTERED_SQL, seconds, 4)
    if not all(shards) or Counter(t for shard in shards for t in shard) != Counter(
        REGISTERED_SQL
    ):
        raise ValueError("Incomplete SQL partition")
    return shards
