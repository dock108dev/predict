"""Compare a full Markets ZIP with an independent ordered census of input transitions.

Run with python -m scripts.reconcile_market_opportunities SNAPSHOT.zip INPUTS.json.
See docs/markets-experiment.md. This reader deliberately imports no app modules.
"""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime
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
    selection_of = {}
    expected = {}
    for event in transitions:
        offer = event['offer_id']
        bound = selection_of.get(offer)
        if not event['eligible'] or F(event['expected_profit']) <= 0:
            if bound is not None:
                del active[bound], selection_of[offer]
            continue
        # Keep the native ID in the revision witness. Replacing it retires
        # the old ID, so a later withdrawal of that alias has no effect.
        selection = (event.get('game'), event.get('venue'), event.get('selection_key', offer))
        if bound is not None and bound != selection:
            del active[bound]
        key = (offer, event['cause'])
        prior_offer, origin, prior = active.get(selection, (None, key, None))
        if prior_offer == offer and event['terms'] == prior:
            continue
        if key in expected or not event['terms'] or F(event['debit']) <= 0:
            raise ValueError('invalid independent revision')
        if prior_offer is not None:
            del selection_of[prior_offer]
        active[selection] = offer, origin, event['terms']
        selection_of[offer] = selection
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
        dispatched = (attempt['exchange_sent_at'] or attempt['sent_at']) and attempt['sportsbook_requested_at']
        if dispatched:
            both += 1
            covered.add(oid)
            if seen[key][2]:
                actionable.add(oid)
            decisive += attempt['disposition'] in ('confirmed','price_moved','insufficient_depth','edge_below_threshold')
        decision = json.loads(attempt['main_decision'] or '{}')
        if decision.get('winner') == key[0]:
            selected.add(attempt['id'])
        if attempt['paper_status'] == 'filled':
            if (not dispatched or attempt['disposition'] != 'confirmed' or attempt['id'] not in selected
                    or attempt['canonical_game_id'] in filled or expected.get(key) != seen[key]):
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


def by_game_venue(transitions, expected, intervals, revisions, attempts):
    """Retain even a whole missing game when the source supplies its scope."""
    scopes, observed = {}, {}
    offers = defaultdict(set)
    groups = defaultdict(lambda: dict(expected={}, intervals=[], revisions=[], attempts=[]))
    for item in intervals:
        scope = item['game'], item['venue']
        scopes[item['opportunity_id']] = scope
        groups[scope]['intervals'].append(item)
    for row in revisions:
        # Replacement IDs can share an interval. A subsequent remap can
        # also bind the same native ID to a new game in a new interval.
        scope = scopes[row['opportunity_id']]
        if row['game'] != scope[0]:
            raise ValueError('revision game mismatch')
        observed[row['offer_id'], row['cause']] = scope
        offers[row['offer_id']].add(scope)
        groups[scope]['revisions'].append(row)
    for row in attempts:
        scope = scopes[row['opportunity_id']]
        if (row['canonical_game_id'], row['venue']) != scope:
            raise ValueError('attempt scope mismatch')
        groups[scope]['attempts'].append(row)
    for event in transitions:
        key = event['offer_id'], event.get('cause')
        if key not in expected:
            continue
        scope = observed.get(key)
        if 'game' in event or 'venue' in event:
            supplied = event['game'], event['venue']
            if scope and supplied != scope:
                raise ValueError('source scope mismatch')
            scope = supplied
        elif not scope and len(offers[key[0]]) == 1:
            scope, = offers[key[0]]
        groups[scope or ('', '')]['expected'][key] = expected[key]
    return [dict(game=game or None, venue=venue or None, **reconcile(**group))
            for (game, venue), group in sorted(groups.items())]


def check_range_gaps(manifest, intervals, revisions, attempts):
    """Independently check the gap population and links on newer ZIPs."""
    if 'range_uncovered_reasons' not in manifest:
        return
    last = {r['opportunity_id']: r for r in revisions if r['purchase_range']=='True'}
    eligible = {r['id'] for r in revisions if r['purchase_range']=='True'}
    latest, paired = {}, set()
    for row in attempts:
        rid = row['market_revision_id']
        if rid not in eligible:
            continue
        if (row['exchange_sent_at'] or row['sent_at']) and row['sportsbook_requested_at']:
            paired.add(row['opportunity_id'])
        if rid not in latest or int(row['id']) > int(latest[rid]['id']):
            latest[rid] = row
    reasons = Counter()
    for interval in intervals:
        oid = interval['opportunity_id']
        revision = last.get(oid) if oid not in paired else None
        rid = revision['id'] if revision else ''
        check = latest.get(rid, {})
        exchange = check.get('exchange_sent_at') or check.get('sent_at')
        sports = check.get('sportsbook_requested_at')
        missing = ('sportsbook' if exchange else 'exchange' if sports else 'both') if rid else ''
        reason = interval['range_gap_reason']
        if (interval['range_gap_revision_id'] != rid or interval['range_gap_attempt_id'] != check.get('id', '')
                or interval['range_gap_missing'] != missing or bool(reason) != bool(rid)):
            raise ValueError('purchase-range gap evidence mismatch')
        if reason:
            reasons[reason] += 1
    if dict(reasons) != manifest['range_uncovered_reasons']:
        raise ValueError('purchase-range gap summary mismatch')


def instant(value):
    at = datetime.fromisoformat(value)
    if at.utcoffset() is None:
        raise ValueError('clock requires an offset')
    return at


def check_reviewer(rows, revisions, attempts, sources):
    """Rebuild the joins from evidence instead of accepting summary counts."""
    versions = {}
    previous = ''
    for version in rows('rules.csv'):
        key = version['id']
        if key in versions or version['prior_id'] != previous or (not versions and key != '0'):
            raise ValueError('invalid rule history')
        versions[key] = json.loads(version['rules'])
        previous = key if key != '0' else ''
    by_id = {}
    for revision in revisions:
        original = json.loads(revision['original'])
        proof = original['markets']
        source = sources.get((revision['offer_id'],revision['cause']))
        if (instant(original['cutoff']) != instant(revision['observed_at'])
                or source and (instant(source['observed_at']) != instant(revision['observed_at'])
                               or source['venue'] != original['row']['venue'] or source['game'] != revision['game'])):
            raise ValueError('source clock or scope mismatch')
        if versions.get(proof['rule_id']) != proof['rules']:
            raise ValueError('revision rule mismatch')
        by_id[revision['id']] = revision['opportunity_id'], proof['rule_id']
    affected = defaultdict(set)
    links = set()
    for link in rows('incident_members.csv'):
        key, rid = link['incident_id'], link['revision_id']
        if (key,rid) in links or by_id[rid][0] != link['opportunity_id']:
            raise ValueError('invalid incident membership')
        links.add((key,rid))
        affected[key].add(link['opportunity_id'])
    incidents = rows('incidents.csv')
    if (len(incidents) != len(affected) or {i['id']:int(i['intervals']) for i in incidents}
            != {key:len(values) for key,values in affected.items()}):
        raise ValueError('incident impact mismatch')

    def calls(a):
        if a['sportsbook_requested_at']:
            yield ('sportsgameodds','verification',a['sportsbook_request_id'],a['sportsbook_requested_at'],
                   a['sportsbook_credits'])
        for phase in ('verification','execution'):
            for request in json.loads(a[phase+'_requests'] or '[]'):
                if request['requested_at']:
                    yield a['venue'],phase,request['receipt_id'] or '',request['requested_at'],''

    expected = defaultdict(list)
    credits = {}
    paid_ids = set()
    for a in attempts:
        version = a['rule_id']
        if by_id[a['market_revision_id']][1] != version or versions[version] != json.loads(a['paper_rules']):
            raise ValueError('attempt rule mismatch')
        for provider,phase,request,clock,cost in calls(a):
            key = provider,phase,request,clock
            expected[key].append(a['id'])
            if cost and credits.setdefault(key,cost) != cost:
                raise ValueError('conflicting charges')
    actual = defaultdict(list)
    for r in rows('requests.csv'):
        key = r['provider'],r['phase'],r['request_id'],r['requested_at']
        if r['request_id']:
            identity = (r['provider'],r['request_id'])
            if identity in paid_ids:
                raise ValueError('duplicate request')
            paid_ids.add(identity)
        if credits.get(key,'') != r['credits']:
            raise ValueError('request charge mismatch')
        actual[key].extend(json.loads(r['members']))
    if actual.keys() != expected.keys() or any(sorted(actual[k]) != sorted(v) for k,v in expected.items()):
        raise ValueError('request members mismatch')
    return dict(incidents=len(affected), incident_intervals=sum(map(len,affected.values())),
                known_credits=sum(int(c) for c in credits.values()))


def reservations(path, run_id, anchors, attempts):
    """Join a coordinated, read-only ledger copy. Never infer sends from holds."""
    from contextlib import closing
    import sqlite3

    keys = {a['possible_pull_id']:a['observation_id'] for a in anchors}
    if (len(keys) != len(anchors) or set(keys.values()) != {a['id'] for a in attempts}
            or any(key != f'paper.{run_id}.{mid}' for key,mid in keys.items())):
        raise ValueError('invalid reservation anchors')
    known = {a['sportsbook_request_id']:a['sportsbook_credits'] for a in attempts if a['sportsbook_request_id']}
    records, matched = [], set()
    prefix = f'paper.{run_id}.'
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True)) as db:
        for pull,request,status,reserved,charged in db.execute("""
                SELECT t.pull_id,r.id,r.status,r.reserved,r.charged
                FROM sgo_request_trace t JOIN sgo_object_reservation r ON r.id=t.reservation_id
                WHERE t.lane='availability' AND substr(t.pull_id,1,?)=? ORDER BY r.created_at,r.id""",
                (len(prefix),prefix)):
            if pull not in keys or pull in matched:
                raise ValueError('unknown or repeated reservation anchor')
            matched.add(pull)
            if known.get(request) and int(known[request]) != charged:
                raise ValueError('ledger charge mismatch')
            records.append(dict(anchor=keys[pull],request_id=request,status=status,reserved=reserved,
                                charged=charged,linked_to_saved_request=request in known))
    return dict(reservations=records, unmatched_requests=sorted(known.keys()-{r['request_id'] for r in records}),
                unresolved_objects=sum(max(r['reserved'],r['charged'] or 0)
                                       for r in records if r['status']!='resolved'))


def evaluate(snapshot, source, *, ledger=None):
    with ZipFile(snapshot) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        if (manifest['version'] not in ('markets-1','markets-2') or manifest['scope'] != 'full_run'
                or manifest['frontier']['gap'] or manifest['frontier']['pending']
                or source['run_id'] != manifest['run_id'] or source['cut'] != manifest['cut']):
            raise ValueError('incomplete or incompatible cut')

        def rows(name):
            with archive.open(name) as stream, TextIOWrapper(stream, encoding='utf-8', newline='') as text:
                records = list(csv.DictReader(text))
            if (len(records) != manifest['file_counts'][name]
                    or any(r.get('run_id',source['run_id']) != source['run_id'] for r in records)):
                raise ValueError('file count or run mismatch')
            return records

        previous = csv.field_size_limit(4 * 1024 * 1024)
        try:
            inputs = (census(source['transitions']), rows('intervals.csv'),
                      rows('revisions.csv'), rows('opportunities.csv'))
            # Whole-run checks catch duplicate fills spanning different venues.
            result = reconcile(*inputs)
            check_range_gaps(manifest, *inputs[1:])
            if manifest['version']=='markets-2':
                sources = {(t['offer_id'],t['cause']): t for t in source['transitions']
                           if t['eligible'] and F(t['expected_profit']) > 0}
                if any(not all(t.get(k) for k in ('game','venue','observed_at')) for t in sources.values()):
                    raise ValueError('missing source clock or scope')
                result['reviewer'] = check_reviewer(rows, *inputs[2:], sources)
                if ledger:
                    result['account'] = reservations(ledger, source['run_id'], rows('reservation_keys.csv'), inputs[3])
            elif ledger:
                raise ValueError('reservation anchors require reviewer evidence')
            result['by_game_venue'] = by_game_venue(source['transitions'], *inputs)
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
    parser.add_argument('--ledger',type=Path,help='Coordinated offline SportsGameOdds SQLite copy')
    args = parser.parse_args()
    result = evaluate(args.snapshot, json.loads(args.inputs.read_text(encoding='utf-8')), ledger=args.ledger)
    print(json.dumps(result, indent=2))
    raise SystemExit(int(bool(result['missing'] or result['unsupported'])))
