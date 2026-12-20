"""Compact history of admitted quotes, with explicit evidence and coverage limits."""
from datetime import timedelta, timezone
from contextlib import contextmanager
from decimal import Decimal
from hashlib import sha256
import logging
import os

from psycopg.types.json import Jsonb

from .odds_retention import pregame, sgo_pregame
from .store import encoded, exact_time, stamp

STAGING_MAX = 64 * 1024 * 1024
SQL_RUNWAY = 192 * 1024 * 1024
MAX_BATCH_ROWS = 1024
MAX_BATCH_BYTES = 512 * 1024
FEEDS = frozenset(('kalshi', 'polymarket_us', 'sportsgameodds'))
VERSION = 1
LOGGER = logging.getLogger(__name__)


def enabled():
    return os.environ.get('PREDICT_ODDS_ARCHIVE_CAPTURE') == '1'


def digest(value):
    return sha256(encoded(value)).hexdigest()


def decimal_key(value):
    if value is None:
        return None
    number = Decimal(value)
    # Decimal.normalize() rounds to the ambient context precision.
    sign, digits, exponent = number.as_tuple()
    if not any(digits):
        return [0, '0', 0]
    digits = ''.join(map(str, digits))
    trimmed = digits.rstrip('0')
    return [sign, trimmed, exponent + len(digits) - len(trimmed)]


def observation(feed, kind, identity, event, source_at, received_at, evidence, data,
                *, material=None, expires_at=None):
    scope = digest([feed, event, identity])
    body = [VERSION, kind, scope, event, source_at, received_at, evidence, data]
    encoded_body = encoded(body)
    received = stamp(received_at)
    return dict(id=sha256(encoded_body).hexdigest(), identity=digest([kind,scope]),
                material=digest(data if material is None else material),
                day=received.astimezone(timezone.utc).date().isoformat(),
                received_at=received_at,
                expires_at=expires_at or (received + timedelta(days=2)).isoformat(),
                bytes=len(encoded_body), body=body)


def facts_without_transport(facts):
    if isinstance(facts, list):
        return [facts_without_transport(item) for item in facts]
    if isinstance(facts, dict):
        return {key: facts_without_transport(value) for key, value in facts.items()
                if key not in ('received_at', 'observed_at', 'projected_at', 'receipt_sha256',
                               'material_sha256', 'observed_at_from_quote_receipt')}
    return facts


def normalized_definition(prepared, event, event_revision, contract_revision, *, link=None, event_cache=None):
    # A schedule or lifecycle change can replace the event after preparation.
    # Only the exact accepted definition may use the earlier projection.
    projection = prepared.get('archive_definition')
    if (projection is not None and projection[0] == link and event_revision == prepared['event_revision']
            and contract_revision == prepared['contract_revision']):
        return projection[1]
    source = prepared['source']
    feed = source['provider']
    quote = prepared['quote']
    meta = prepared['contract'].get('comparison_source_metadata') or {}
    if not pregame(event['scheduled_start'], prepared['received_at'], source_at=prepared['source_at'],
                   phase=meta.get('phase') if meta.get('phase') != 'unknown' else None,
                   status=meta.get('provider_event_status'), event=event):
        return ()
    contract = facts_without_transport(prepared['contract'])
    matching = {name: contract.pop(name) for name in
                ('verified', 'orientation_evidence', 'event_scope') if name in contract}
    data = dict(event_id=prepared['event_id'], contract_id=prepared['contract_id'],
                source=source, contract=contract,
                quote_rules={name: quote[name] for name in
                             ('rule_note', 'cost_note', 'rules_differ', 'native_predicate',
                              'freshness_policy') if name in quote},
                units={name: value for name, value in quote['original'].items()
                       if name not in ('value', 'native_value')})
    if link:
        data['reference_identity'] = link[0]
    expiry = (stamp(event['scheduled_start']) + timedelta(days=2)).isoformat()
    key = feed, prepared['event_id'], source['native_event_id'], prepared['received_at'], event_revision
    event_observation = event_cache.get(key) if event_cache is not None else None
    if event_observation is None:
        event_observation = observation(feed, 'event', prepared['event_id'], source['native_event_id'],
                                        None, prepared['received_at'], event_revision,
                                        facts_without_transport(event), expires_at=expiry)
        if event_cache is not None:
            event_cache[key] = event_observation
    definition = observation(feed, 'definition', prepared['contract_id'], source['native_event_id'],
                             None, prepared['received_at'], contract_revision, data,
                             expires_at=expiry)
    match = observation(feed, 'matching', prepared['contract_id'], source['native_event_id'],
                        None, prepared['received_at'], contract_revision, matching, expires_at=expiry)
    if not link or prepared['missing']:
        return event_observation, definition, match
    original = quote['original']
    execution = [original['value'], original['units'], original['quantity_units'], quote['state']]
    execution_quote = observation(feed, 'execution_quote', prepared['contract_id'], source['native_event_id'],
                                  prepared['source_at'], prepared['received_at'], [*link,prepared['revision']],
                                  execution, expires_at=expiry)
    return event_observation, definition, match, execution_quote


def native_book(book, *, revision, event, starts_at):
    raw = book['raw']
    ref = raw['ref']
    feed, event_id, market = ref['venue'], ref['event_id'], ref['market_id']
    state = book['state']
    sequence = str(book['sequence']) if book.get('sequence') is not None else None
    received, source = raw['received_at'], raw.get('exchange_at')
    if not pregame(starts_at, received, source_at=source, event=event):
        return ()
    expires_at = (stamp(starts_at) + timedelta(days=2)).isoformat()
    confirmation = book.get('book_confirmation')
    witness = [revision, sequence]
    closed = state in ('closed', 'settled', 'canceled')
    top = []
    for outcome in book['outcomes']:
        for side in ('asks', 'bids'):
            ladder = outcome[side]
            level = (ladder['levels'] or [None])[0] if ladder else None
            price = level['price']['value'] if level is not None and not closed else None
            quantity = level['quantity']['value'] if level is not None and not closed else None
            units = level['price'].get('unit', level['price'].get('units', 'usd_per_contract')) if level else None
            availability = 'closed' if closed else 'missing_side' if ladder is None else 'empty' if level is None else state
            identity = [market, outcome['outcome_id'], side]
            data = [*identity, price, units, quantity, book['quantity_unit'], availability]
            material = [decimal_key(price), units, decimal_key(quantity), book['quantity_unit'], availability]
            top.append(observation(feed, 'top', identity, event_id, source, received, witness, data,
                                   material=material, expires_at=expires_at))
    if confirmation:
        top.append(observation(feed, 'confirmation', market, event_id, source, received, witness,
                               [market, confirmation], expires_at=expires_at))
    elif not closed and source:
        # An unchanged top with advancing depth time can refresh price authority.
        # Keep the earliest evidenced clock in each bucket. Replay may only
        # renew the prior top for this exact market from this receipt onward.
        top.append(observation(feed, 'book_clock', market, event_id, source, received, witness,
                               [market], material=int(exact_time(source) // 15), expires_at=expires_at))
    if closed:
        top.append(observation(feed, 'book_status', market, event_id, source, received, witness,
                               [market, state], expires_at=expires_at))
    return top


def sgo_material(facts):
    return [decimal_key(facts['price_american']), facts['available'], facts['provider_available'],
            facts['unavailable_reason'], facts['fair']]


def _sgo_observations(row):
    facts = row['facts']
    if not sgo_pregame(facts):
        return (), None, None
    event = row['event_id']
    feed = 'sportsgameodds'
    source, received = facts['source_at'], facts['received_at']
    evidence = [row['revision'], facts['receipt_sha256'], facts['source_at_original']]
    # Keep the original price, and any source-provided fair price as an input
    # witness, with an explicit null size (the provider exposes no executable size).
    price = facts['price_american']
    context = {name: facts[name] for name in
               ('odd_id', 'opposing_odd_id', 'venue', 'line', 'period', 'market', 'side',
                'settlement', 'alternate', 'consensus') if name in facts}
    event_facts = {name: facts[name] for name in
                   ('aliases', 'league', 'teams', 'starts_at', 'event_status', 'phase')}
    payload = [price, 'american_odds', None, None, facts['available'], facts['provider_available'],
               facts['unavailable_reason'], facts['fair']]
    material = sgo_material(facts)
    expiry = max(stamp(facts['starts_at']) + timedelta(days=2),
                 stamp(received) + timedelta(days=1)).isoformat()
    items = [
        observation(feed, 'top', row['id'], event, source, received, evidence, payload,
                    material=material, expires_at=expiry),
        observation(feed, 'definition', row['id'], event, source, received, evidence,
                    context, expires_at=expiry),
        observation(feed, 'event', event, event, source, received, evidence, event_facts,
                    expires_at=expiry),
    ]
    # Prepare the potential same-price witness before taking the source
    # writer fence. Its inclusion still depends on the actual displaced head.
    clock = observation(feed, 'quote_clock', row['id'], event, source, received, evidence, [],
                        material=int(exact_time(source) // 300), expires_at=expiry) if source else None
    return items, material, clock


def sgo_quote(row, previous=None, *, projection=None):
    items, material, clock = projection if projection is not None else _sgo_observations(row)
    if not items:
        return ()
    # Compare against the exact prior owner under the writer lock, including
    # on retry. Never mutate an earlier attempt's prepared items.
    if clock and previous and sgo_material(previous['facts']) == material:
        return [*items, clock]
    return items


def prepare_sgo(rows, offers, links):
    """Prepare one validated page. Selection, ordering and staging stay in SQL admission."""
    projections = {}
    if not enabled():
        return projections
    # A projection error belongs to capture() only if its quote wins. Leave
    # that item on the ordinary path so a gap cannot reject paid evidence.
    for row in rows:
        try:
            projections[row['id']] = _sgo_observations(row)
        except Exception:
            continue
    # Retain exact occurrence and receipt identity. A page may have
    # hundreds of contracts backed by one immutable event observation.
    events = {}
    for offer in offers:
        link = links[offer['contract_id']]
        try:
            items = normalized_definition(offer, offer['event'], offer['event_revision'],
                                          offer['contract_revision'], link=link, event_cache=events)
        except Exception:
            continue
        offer['archive_definition'] = link, items
    return projections


def source_status(feed, state, at):
    facts = {field: state[field] for field in ('state', 'reason_code', 'observed_sports') if field in state}
    return (observation(feed, 'source_status', feed, None, None, at, None, facts),)


def sgo_page(row):
    at = row['received_at']
    refs = row['sgo_reference_rows']
    receipt = row.get('receipt_sha256') or (refs[0]['facts']['receipt_sha256'] if refs else None)
    # The page receipt attests transport/admission, never freshness for an
    # individual bookmaker quote. No success inferred across omitted events.
    pregame_ids = {frame['event_id'] for frame in row['sgo_event_frames'] if sgo_pregame(frame['facts'])}
    events = sorted((event, league) for event, league in row['event_scopes'].items() if event in pregame_ids)
    if not events:
        return ()
    result = [observation('sportsgameodds', 'page_receipt', row['sport'], None, None, at,
                          receipt, events, material=[at, receipt, events])]
    if row.get('collection_run'):
        # Every successful collection is retained, including unchanged prices.
        # Run receipt time never replaces any individual source timestamp.
        for event, league in events:
            data = dict(collection_run=row['collection_run'], league=league,
                        records=[r for r in row['records'] if r['event']['id']==event],
                        references=[r for r in refs if r['event_id']==event],
                        frames=[f for f in row['sgo_event_frames'] if f['event_id']==event])
            result.append(observation('sportsgameodds', 'collection_snapshot',
                                      [row['collection_run']['id'],event],event,None,at,receipt,data,
                                      material=[row['collection_run']['id'],at,receipt,event]))
    return tuple(result)


def observation_gap(key, at, reason, *, event):
    if event is None or not pregame(event.get('scheduled_start'), at, event=event):
        return ()
    feed, event_id, market = key
    return (observation(feed, 'discovery_gap', market, event_id, None, at, None,
                        [market, reason], material=[at, reason] if reason!='discovery_suspected_absent'
                        else [int(exact_time(at)//900), reason]),)


def runtime_status(feed, owner, at):
    facts = dict(state=owner['state'], dispatch=owner['dispatch'],
                 global_stopped=owner['global_stopped'], paused=feed in owner['paused_sources'],
                 runtime_id=str(owner['runtime_id']))
    return (observation(feed, 'runtime_status', feed, None, None, at, None, facts),)


@contextmanager
def capture(db):
    """Called inside admission, outside any pipelined SQL command region."""
    work = [] if enabled() else None
    yield work
    if not work:
        return
    grouped = {}
    for feed, builder, args, kwargs in work:
        try:
            grouped.setdefault(feed, []).extend(builder(*args, **kwargs))
        except Exception:
            LOGGER.exception('Odds archive could not project admitted %s evidence', feed)
            note_gap(db, feed, 1, 'archive_projection_failed')
    for feed, items in grouped.items():
        record(db, feed, items)


def gap(db, feed, count, reason, *, earliest=None, latest=None):
    db.execute('''INSERT INTO odds_archive_feed_status
        (feed,skipped,first_gap_at,last_gap_at,gap_reason)
        VALUES (%s,%s,COALESCE(%s,clock_timestamp()),COALESCE(%s,clock_timestamp()),%s)
        ON CONFLICT(feed) DO UPDATE SET
            skipped=odds_archive_feed_status.skipped+excluded.skipped,
            first_gap_at=LEAST(odds_archive_feed_status.first_gap_at,excluded.first_gap_at),
            last_gap_at=GREATEST(odds_archive_feed_status.last_gap_at,excluded.last_gap_at),
            gap_reason=excluded.gap_reason''', (feed,count,earliest,latest,reason))


@contextmanager
def archive_write(db):
    with db.transaction():
        previous_timeout = db.execute("SELECT current_setting('lock_timeout') timeout").fetchone()['timeout']
        db.execute("SET LOCAL lock_timeout='200ms'")
        yield
        db.execute("SELECT set_config('lock_timeout',%s,true)", (previous_timeout,))


def note_gap(db, feed, count, reason, **bounds):
    try:
        with archive_write(db):
            # Use the same lock order as staging and acknowledgement even
            # when the original staging savepoint has already rolled back.
            db.execute('SELECT 1 FROM odds_archive_usage WHERE singleton FOR UPDATE')
            gap(db, feed, count, reason, **bounds)
    except Exception:
        LOGGER.exception('Could not persist odds archive gap for %s', feed)


INPUT = '''SELECT ord, decode(id,'hex') id, decode(identity,'hex') identity,
    decode(material,'hex') material, day, received_at, expires_at, bytes, body
    FROM jsonb_to_recordset(%s) AS input(ord integer,id text,identity text,material text,day date,
                              received_at timestamptz,expires_at timestamptz,bytes integer,body jsonb)'''


def _append(db, feed, rows, limit, collection_runway, *, checked_heads=False):
    """Current-row lock owns admission order. The usage row serializes only ack."""
    from app.collection.current_storage_policy import BOARD_SQL_BYTE_CAP, SQL_BYTE_CAP, disk_capacity, sql_allocation_usage
    from .store import ROOT

    # Duplicates in a batch must preserve successive moves. Partition them in
    # the caller, where receipt order is the exact source writer's order.
    total_bytes, shared_bytes, _ = sql_allocation_usage(db)
    disk = disk_capacity(ROOT / '.local/postgres', collection_runway)
    runway = max(SQL_RUNWAY, collection_runway)
    with db.transaction():
        staged_bytes = db.execute('SELECT staged_bytes FROM odds_archive_usage WHERE singleton FOR UPDATE').fetchone()['staged_bytes']
        allowances = {
            'archive_staging_limit': limit - staged_bytes,
            'archive_shared_sql_headroom': (SQL_BYTE_CAP - runway - shared_bytes) // 3,
            'archive_combined_sql_headroom': (SQL_BYTE_CAP + BOARD_SQL_BYTE_CAP - runway - total_bytes) // 3,
            'archive_disk_headroom': (disk['free_bytes'] - disk['required_bytes']) // 3,
        }
        bound = min(allowances, key=allowances.get)
        allowance = max(0, allowances[bound])
        head_join = '' if checked_heads else 'LEFT JOIN odds_archive_head h USING(identity)'
        material = '' if checked_heads else 'i.material IS DISTINCT FROM h.material AND'
        result = db.execute(f'''WITH offered AS ({INPUT}), changes AS (
            SELECT i.* FROM offered i {head_join}
            WHERE {material} NOT EXISTS(SELECT 1 FROM odds_archive_stage s WHERE s.id=i.id)
        ), ranked AS MATERIALIZED (
            SELECT c.*,sum(bytes) OVER (ORDER BY ord)<=%s AS fits FROM changes c
        ), accepted AS (
            SELECT * FROM ranked WHERE fits
        ), staged AS (
            INSERT INTO odds_archive_stage(id,feed,receipt_day,received_at,bytes,body)
            SELECT id,%s,day,received_at,bytes,body FROM accepted RETURNING bytes
        ), heads AS (
            INSERT INTO odds_archive_head(identity,material,expires_at)
            SELECT identity,material,expires_at FROM accepted
            ON CONFLICT(identity) DO UPDATE SET material=excluded.material,expires_at=excluded.expires_at
        ), dropped AS (
            SELECT count(*) skipped,min(received_at) earliest,max(received_at) latest FROM ranked WHERE NOT fits
        )
        SELECT (SELECT COALESCE(sum(bytes),0) FROM staged) bytes,
            (SELECT count(*) FROM staged) staged,dropped.* FROM dropped''',
            (Jsonb(rows), allowance, feed)).fetchone()
        if result['staged']:
            db.execute('UPDATE odds_archive_usage SET staged_bytes=staged_bytes+%s WHERE singleton', (result['bytes'],))
            db.execute('''INSERT INTO odds_archive_feed_status(feed,staged,last_staged_at)
                VALUES (%s,%s,clock_timestamp()) ON CONFLICT(feed) DO UPDATE SET
                staged=odds_archive_feed_status.staged+excluded.staged,last_staged_at=excluded.last_staged_at''',
                (feed,result['staged']))
        if result['skipped']:
            gap(db,feed,result['skipped'],bound,
                earliest=result['earliest'],latest=result['latest'])


def _skip_confirmed_heads(db, items):
    """Discard only a leading run that SQL would already discard.

    One SGO page repeats thousands of top prices and definitions. Compare
    their two digests before uploading the bodies or charging a staging
    batch. Once an identity moves, leave its entire remaining sequence to
    the normal ordered writer, including any return to the original price.
    """
    db.execute('SELECT 1 FROM odds_archive_usage WHERE singleton FOR UPDATE')
    first = {}
    for item in items:
        first.setdefault(item['identity'], item['material'])
    # At several thousand input keys a plain join scans the entire retained
    # archive. Probe the exact identity index for each input instead.
    confirmed = {row['key'] for row in db.execute('''
        SELECT i.key FROM unnest(%s::text[],%s::text[]) i(key,material)
        CROSS JOIN LATERAL (SELECT 1 FROM odds_archive_head h
            WHERE h.identity=decode(i.key,'hex') AND h.material=decode(i.material,'hex')
            LIMIT 1) matched''', (list(first), list(first.values())))}
    remaining = []
    for item in items:
        identity = item['identity']
        if identity in confirmed:
            if item['material'] == first[identity]:
                continue
            confirmed.remove(identity)
        remaining.append(item)
    return remaining


def record(db, feed, items, *, limit=STAGING_MAX):
    if feed not in FEEDS:
        raise ValueError('odds_archive_unknown_feed')
    if not items:
        return
    pending = {}
    size = 0
    try:
        with archive_write(db):
            from app.research.experiment import late_storage_commitments, ordinary_page_runway, sql_runway_bytes

            prechecked = feed == 'sportsgameodds' and len(items) > MAX_BATCH_ROWS
            if prechecked:
                items = _skip_confirmed_heads(db, items)
                if not items:
                    return
            late = late_storage_commitments(db, include_holds=True)
            collection_runway = sql_runway_bytes(late['capacity_bytes'] + ordinary_page_runway())
            # Under the usage row lock the first remaining material for
            # each identity already differs from its head. A later batch
            # may revisit an identity that moved (or failed to fit). In
            # that case compare against the actual SQL head again.
            attempted = set()

            def flush():
                _append(db, feed, list(pending.values()), limit, collection_runway,
                        checked_heads=prechecked and attempted.isdisjoint(pending))
                if prechecked:
                    attempted.update(pending)
                pending.clear()

            # Preserve per-identity order, but avoid writing repeated event
            # definitions seen on every side of a page.
            for item in items:
                prior = pending.get(item['identity'])
                if prior and prior['material'] == item['material']:
                    continue
                if prior or len(pending) >= MAX_BATCH_ROWS or pending and size + item['bytes'] > MAX_BATCH_BYTES:
                    flush()
                    size = 0
                pending[item['identity']] = dict(item, ord=len(pending))
                size += item['bytes']
            if pending:
                flush()
    except Exception:
        # An archive statement failure rolls back its savepoint, while normal
        # source admission keeps its own independently guarded transaction.
        LOGGER.exception('Odds archive staging failed for %s', feed)
        clocks = [stamp(item['received_at']) for item in items]
        note_gap(db, feed, len(items), 'staging_write_failed', earliest=min(clocks), latest=max(clocks))
