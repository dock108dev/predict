"""Exact SportsGameOdds item evidence from the owning admission transaction."""

from collections import Counter, defaultdict

from app.diagnostics import failure

from .current_rows import event_id
from .receipt_audit import MAX_FACT_BYTES, RETENTION, gap, optional_write, record_items
from .store import encoded


def page_evidence(receipt, scopes, rows, outcomes):
    """Keep small main-family counts with ordinary exact-ID pulls, independent of the use index."""
    members = receipt['membership']['event_ids']
    if not members or len(members) > 25:
        return None
    events = {key: dict(counts={}, families=[]) for key in members if key in scopes}
    for row in rows:
        event = events.get(row['event_id'])
        result = outcomes.get(row['id'])
        if event is None or not result:
            continue
        disposition = result[0]
        counts = event['counts']
        counts[disposition] = counts.get(disposition, 0) + 1
        facts = row['facts']
        family = facts['market']
        if (disposition in ('admitted', 'unchanged') and facts['available']
                and facts.get('period') == 'game' and facts.get('alternate') is False
                and family in ('moneyline', 'spread', 'total') and family not in event['families']):
            event['families'].append(family)
    evidence = dict(attempt_id=receipt['attempt_id'], events=events)
    return evidence if events and len(encoded(evidence)) <= MAX_FACT_BYTES else None


def _bounded(destinations):
    used = 512
    kept = []
    for entry in destinations:
        size = len(encoded(entry)) + 1
        if used + size > MAX_FACT_BYTES:
            continue
        kept.append(entry)
        used += size
    return kept


@optional_write('sgo_items')
def record(db, receipt, *, scopes=(), retrieval=None, reference_rows=(), outcomes=None,
           frames=(), working_links=None, rejected=None, lifecycle=()):
    """Count provider events and attach the exact downstream outcomes known now."""
    returned = receipt['membership']['event_ids']
    if not returned:
        return True
    outcomes = outcomes or {}
    working_links = working_links or {}
    scope_set = set(scopes)
    excluded = set((retrieval or {}).get('unexpected_event_ids', ()))
    items, references, destinations = [], defaultdict(list), defaultdict(list)
    if scope_set:
        current_keys = {event_id('sportsgameodds', key): key for key in scope_set}
        for row in db.execute('SELECT id FROM public.current_event WHERE id=ANY(%s)',
                              (list(current_keys),)):
            destinations[current_keys[row['id']]].append(dict(kind='working_game', **row))
    for row in lifecycle:
        if row['kind'] in ('event_lifecycle', 'line_replaced', 'line_restored'):
            destinations[row['event_id']].append(dict(kind=row['kind'], id=row['input_id'],
                                                      revision=row['revision']))
    for row in reference_rows:
        key = row['id']
        disposition, revision, reason = outcomes[key]
        facts = row['facts']
        references[row['event_id']].append(dict(kind='reference', id=key, revision=revision,
            venue=row['bookmaker_id'], market=facts['market'], line=facts['line'], side=facts['side'],
            disposition=disposition, reason=reason))
    if working_links:
        event_for_reference = {row['id']: row['event_id'] for row in reference_rows}
        for row in db.execute('''SELECT contract_id AS id,revision,sgo_quote_id,sgo_quote_revision
                FROM public.current_offer_storage WHERE contract_id=ANY(%s)''', (list(working_links),)):
            candidate = (row['sgo_quote_id'], row['sgo_quote_revision'])
            if candidate == working_links[row['id']]:
                destinations[event_for_reference[candidate[0]]].append(dict(kind='working_offer', **row))
    for key in returned:
        if key not in scope_set or rejected:
            reason = rejected or ('unexpected_returned_event' if key in excluded else 'outside_working_scope')
            items.append(dict(locator=key, game_id=key, disposition='excluded', reason=reason,
                              last_stage='admission'))
            continue
        if key in frames:
            destinations[key].append(dict(kind='event_frame', id=key, received_at=receipt['received_at']))
        counts = Counter(entry['disposition'] for entry in references[key])
        if counts['admitted']:
            disposition = 'admitted'
        elif counts['withdrawn']:
            disposition = 'withdrawn'
        elif counts['unchanged']:
            disposition = 'unchanged'
        elif key in frames:
            disposition = 'admitted'
        else:
            disposition = 'excluded'
        reason = ('observation_order_preserved_current' if disposition == 'excluded'
                  else 'event_metadata_only' if not references[key] else None)
        all_destinations = destinations[key] + references[key]
        links = _bounded(all_destinations)
        items.append(dict(locator=key, game_id=key, disposition=disposition, reason=reason,
            last_stage='admission', destinations=dict(links=links, reference_counts=dict(counts),
                unaccounted_destination_count=len(all_destinations)-len(links))))
    return record_items(db, f"sgo:{receipt['attempt_id']}", items)


def record_working(db, receipt, **facts):
    """An auxiliary failure is visible and cannot overturn working receipt acceptance."""
    try:
        with db.transaction():
            complete = record(db, receipt, **facts)
    except Exception as error:
        failure(__name__, 'sgo_working_receipt_audit', error)
        try:
            with db.transaction():
                gap(db, 'sgo', 'sgo_items', 'write_unavailable', 1)
        except Exception as gap_error:
            failure(__name__, 'sgo_working_receipt_audit_gap', gap_error)
        complete = False
    return 'recorded' if complete else 'gap'


@optional_write('sgo_receipt_repair')
def repair_receipt_only(db, at):
    """Rebuild missing exclusions from immutable original receipt membership."""
    rows = db.execute("""WITH recent_pulls AS (
        SELECT pull_id,details FROM public.market_pull ORDER BY started_order DESC LIMIT 512
    )
    SELECT r.attempt_id, r.received_at, r.membership, p.details->'event_retrieval' AS retrieval
    FROM recent_pulls p JOIN public.market_pull_receipt r USING (pull_id)
    WHERE r.received_at >= %s AND r.membership @> '{"receipt_only":true}'
      AND EXISTS (SELECT 1 FROM jsonb_array_elements_text(r.membership->'event_ids') event(id)
        WHERE NOT EXISTS (SELECT 1 FROM public.receipt_audit_item i
            WHERE i.receipt_id='sgo:' || r.attempt_id AND i.locator=event.id))
    ORDER BY r.received_at DESC, r.attempt_id LIMIT 8""", (at - RETENTION,)).fetchall()
    for row in rows:
        record_working(db, row, retrieval=row['retrieval'])
