"""Offline only. Run python -m scripts.replay_availability_reader TRACE.json --cost-ms 2113.

Use one 'members' entry per observation result (sportsbook.reader_gate and
exchange), 'traces' from worker_health.diagnostics.availability_reader_traces,
and 'requests' from the same ledger window, including 15 minutes either side.
Each request has lane, start, end (null if unresolved), reserved_at and
charged (null requires reserved). Times are ISO with timezone. Prefer the
actual occupied interval to the HTTP interval when available.

Model one shared reader occupied until the last save. Preserve observed starts
and rolling study exposure, including later reservations. This is an upper
bound on opportunities. It cannot prove account admission, price, EV or fill.
"""

import argparse
from collections import Counter, defaultdict
from datetime import timedelta
import json

from app.collection.availability_sgo import LANE, STUDY_CYCLE_OBJECTS
from app.storage.store import stamp


def replay(members, traces, requests, cost_ms):
    duration = timedelta(milliseconds=cost_ms)
    if duration <= timedelta():
        raise ValueError('positive duration required')
    groups = defaultdict(list)
    for member in members:
        gate = member['sportsbook'].get('reader_gate')
        if gate:
            groups[gate.get('trace_id')].append(member)
    # Heartbeats repeat previous observations. Consume each trace just once.
    by_id = {trace['trace_id']: trace for trace in traces}
    occupied, charges = [], []
    for request in requests:
        study = request['lane'] == LANE
        end = stamp(request['end']) if request['end'] else None
        occupied.append((stamp(request['start']), end, study))
        if study:
            charge = request['charged']
            charges.append((stamp(request['reserved_at']), request['reserved'] if charge is None else charge))
    cycle = timedelta(minutes=15)
    counts = Counter()
    candidates = []
    for key, group in groups.items():
        trace = by_id.get(key)
        if not key or not trace or not trace.get('first_clear_at'):
            counts['no_observed_opening_members'] += len(group)
            continue
        start = stamp(trace['first_clear_at'])
        if any(stamp(m['sportsbook']['reader_gate']['checked_at']) != stamp(trace['checked_at']) for m in group):
            raise ValueError('gate and trace disagree')
        if start < stamp(trace['checked_at']):
            raise ValueError('opening before decision')
        candidates.append((start, key, group))
    free_at = None
    for start, _, group in sorted(candidates):
        finish = start + duration
        timely = [m for m in group if finish <= stamp(m['sportsbook']['reader_gate']['member_deadline'])]
        if not timely:
            counts['insufficient_time_groups'] += 1
            continue
        if free_at and start < free_at:
            counts['competing_candidate_groups'] += 1
            continue
        conflicts = [(t, study) for t, end, study in occupied if t < finish and (end is None or end > start)]
        if conflicts:
            for t, study in conflicts:
                if t < start:
                    counts['already_occupied'] += 1
                elif study:
                    counts['study_starts_at_risk'] += 1
                else:
                    counts['ordinary_starts_at_risk'] += 1
                    counts['ordinary_delay_avoided_ms'] += round((finish-t).total_seconds()*1000)
            continue
        def full(at):
            return sum(n for t, n in charges if at-cycle < t <= at) >= STUDY_CYCLE_OBJECTS

        if full(start):
            counts['cycle_full_groups'] += 1
        elif any(full(t) for t, _ in charges if start < t < start+cycle):
            counts['later_study_credit_conflicts'] += 1
        else:
            free_at = finish
            charges.append((start, 1))
            counts['hypothetical_requests'] += 1
            counts['on_time_members'] += len(timely)
            counts['on_time_exchange_passes'] += sum(
                m.get('exchange', {}).get('timely') is True and m['exchange'].get('disposition') == 'confirmed'
                for m in timely)
    return dict(cost_ms=cost_ms, members=len(members), counts=dict(counts))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trace', type=argparse.FileType('r'))
    parser.add_argument('--cost-ms', type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(replay(**json.load(args.trace), cost_ms=args.cost_ms), indent=2))
