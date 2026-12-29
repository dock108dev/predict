"""Compare a full Markets ZIP with an independent ordered census of input transitions.

Run with python -m scripts.reconcile_market_opportunities SNAPSHOT.zip INPUTS.json.
See docs/markets-experiment.md. This reader deliberately imports no app modules.
"""
import argparse
from collections import defaultdict
import csv
from fractions import Fraction as F
from io import TextIOWrapper
import json
from pathlib import Path
from zipfile import ZipFile


def census(transitions):
    """Each eligible transition supplies independent exact profit and debit.

    Witness renewals repeat a material key. A known exit ends the interval
    even when a later positive has the same terms as a prior entry.
    """
    active = {}
    expected = {}
    for event in transitions:
        offer = event['offer_id']
        if not event['eligible'] or F(event['expected_profit']) <= 0:
            active.pop(offer, None)
            continue
        key = (offer, event['cause'])
        origin, prior = active.get(offer, (key, None))
        if event['terms'] == prior:
            continue
        if key in expected or not event['terms'] or F(event['debit']) <= 0:
            raise ValueError('invalid independent revision')
        active[offer] = origin, event['terms']
        expected[key] = origin, F(event['expected_profit']) / F(event['debit']), event['purchase_range']
    return expected


def _ratio(n, d):
    return dict(numerator=n, denominator=d)


def reconcile(expected, intervals, revisions, attempts):
    seen, origins, ids = {}, {}, {}
    qualifying = set()
    members = defaultdict(list)
    for row in revisions:
        key = (row['offer_id'], row['cause'])
        oid = row['opportunity_id']
        if row['id'] in ids or key in seen or not row['status'] or not oid:
            raise ValueError('duplicate or invalid revision')
        proof = json.loads(row['original'])['markets']
        if proof['cause'] != key[1] or str(proof['purchase_range']) != row['purchase_range']:
            raise ValueError('revision witness mismatch')
        seen[key] = origins.setdefault(oid, key), F(proof['ev']), proof['purchase_range']
        ids[row['id']] = oid, key
        members[oid].append(row['id'])
        if proof['purchase_range']:
            qualifying.add(oid)
    if len(intervals) != len(origins) or {s['opportunity_id'] for s in intervals} != set(origins):
        raise ValueError('missing or duplicate interval')
    for item in intervals:
        ordered = members[item['opportunity_id']]
        if (ordered[0] != item['origin_revision_id'] or ordered[-1] != item['latest_revision_id']
                or len(ordered) != int(item['revision_count'])):
            raise ValueError('interval membership mismatch')
    covered, actionable, selected, filled, checked = set(), set(), set(), set(), set()
    both = decisive = 0
    for attempt in attempts:
        oid, key = ids[attempt['market_revision_id']]
        if (oid != attempt['opportunity_id'] or key[0] != attempt['offer_id']
                or attempt['id'] in checked or F(attempt['markets_ev']) != seen[key][1]):
            raise ValueError('invalid attempt origin')
        checked.add(attempt['id'])
        if (attempt['exchange_sent_at'] or attempt['sent_at']) and attempt['sportsbook_requested_at']:
            both += 1
            covered.add(oid)
            if seen[key][2]:
                actionable.add(oid)
            decisive += attempt['disposition'] in ('confirmed','price_moved','insufficient_depth','edge_below_threshold')
        decision = json.loads(attempt['main_decision'] or '{}')
        if decision.get('winner') == key[0]:
            selected.add(attempt['id'])
        if attempt['paper_status'] == 'filled':
            if attempt['id'] not in selected or attempt['canonical_game_id'] in filled:
                raise ValueError('unsupported or duplicate fill')
            filled.add(attempt['canonical_game_id'])
    matches = {key for key in expected if seen.get(key) == expected[key]}
    starts = {entry[0] for entry in expected.values()}
    return dict(missing=sorted(expected.keys() - matches), unsupported=sorted(seen.keys() - matches),
        metrics=dict(discovery_completeness=_ratio(len(starts & matches), len(starts)),
                     verification_coverage=_ratio(len(covered), len(origins)),
                     purchase_range_verification_coverage=_ratio(len(actionable), len(qualifying)),
                     verification_conclusiveness=_ratio(decisive, both),
                     execution_success=_ratio(len(filled), len(selected))))


def evaluate(snapshot, source):
    with ZipFile(snapshot) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        if (manifest['version'] != 'markets-1' or manifest['scope'] != 'full_run'
                or manifest['frontier']['gap'] or manifest['frontier']['pending']
                or source['run_id'] != manifest['run_id'] or source['cut'] != manifest['cut']):
            raise ValueError('incomplete or incompatible cut')

        def rows(name):
            with archive.open(name) as stream, TextIOWrapper(stream, encoding='utf-8', newline='') as text:
                records = list(csv.DictReader(text))
            if (len(records) != manifest['file_counts'][name]
                    or any(r['run_id'] != source['run_id'] for r in records)):
                raise ValueError('file count or run mismatch')
            return records

        previous = csv.field_size_limit(4 * 1024 * 1024)
        try:
            result = reconcile(census(source['transitions']), rows('intervals.csv'),
                               rows('revisions.csv'), rows('opportunities.csv'))
        finally:
            csv.field_size_limit(previous)
    for name, metric in result['metrics'].items():
        if name != 'discovery_completeness' and manifest['metrics'][name] != metric:
            raise ValueError('report mismatch for ' + name)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot')
    parser.add_argument('inputs', type=Path)
    args = parser.parse_args()
    result = evaluate(args.snapshot, json.loads(args.inputs.read_text(encoding='utf-8')))
    print(json.dumps(result, indent=2))
    raise SystemExit(int(bool(result['missing'] or result['unsupported'])))
