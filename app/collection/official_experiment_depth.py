"""Official market evidence for the cutoff-bound paper decision."""

from datetime import timedelta

from app.collection.native_trading_identity import link as link_game
from app.comparison.native_observation import PMUS_STREAM, STREAM_GAP, WITHDRAWALS, adopt, clock, identity, revision
from app.comparison.reference_scope import REQUEST_BOOKS
from app.comparison.source_clock import NATIVE_BOOK_MAX_AGE_SECONDS
from app.storage import native_trading
from app.storage.sportsgameodds_reference import read_event
from app.storage.store import stamp

PREFIX = 'official:'
VENUES = ('novig', 'kalshi', 'polymarket_us', 'prophetx')


def plan(db, task, at, *, novig_event=None):
    """Start from the committed official catalog, including unresolved sides."""
    event, source = task['event'], task['source_event_id']
    starts = stamp(event['starts_at'])
    rows = db.execute('''SELECT id,record,book,game_link,published_at,snapshot_id
        FROM public.native_trading_offer
        WHERE league=%s AND published_at<=%s
          AND (game_link->>'sgo_event_id'=%s OR (starts_at=%s
               AND record#>>'{event,home}'=%s AND record#>>'{event,away}'=%s))
        ORDER BY venue, family, native_market_id, id''',
        (event['league'], at, source, starts, event['home'], event['away'])).fetchall()
    quotes = read_event(db, source, bookmakers=REQUEST_BOOKS)
    quotes = [row for row in quotes if stamp(row['facts']['received_at']) <= at
              and stamp(row['facts']['starts_at']) == starts]
    novig_events = {r['book']['event_id'] for r in rows if r['book']['venue'] == 'novig'}
    if novig_event:
        novig_events.add(novig_event)
    anchors = native_trading.anchors(db, at, novig_events=novig_events, novig_starts=(starts,))
    return list(rows), anchors, quotes


def match(rows, discovered, anchors, quotes, task, at):
    event, source = task['event'], task['source_event_id']
    starts = stamp(event['starts_at'])
    records = {row['id']: dict(row, game_link=link_game(row['record']['event'], anchors, prior=row['game_link']))
               for row in rows}
    references = native_trading.reference_inputs(source, quotes, at, paper=True)
    for cid, binding in discovered.items():
        record = binding['_record']
        prior = records.get(cid)
        linked = link_game(record['event'], anchors, prior=prior['game_link'] if prior else None)
        native_event = record['event']
        scoped = (stamp(native_event['scheduled_start']) == starts
                  and (native_event['home'], native_event['away']) == (event['home'], event['away']))
        if linked.get('sgo_event_id') != source and not scoped:
            continue
        fresh = {key: value for key, value in binding.items() if not key.startswith('_')}
        if prior:
            # Preserve the last admitted observation for ordering. Use its
            # original evidence if refreshed identity fails to acquire a book.
            records[cid] = dict(prior, terms=fresh, record=record, game_link=linked)
        else:
            records[cid] = dict(id=cid, record=record, game_link=linked, book=fresh,
                                published_at=None, snapshot_id=None)
    candidates = {}
    for row in records.values():
        record, link = row['record'], row['game_link']
        exact = (link['status'] == 'matched' and link['sgo_event_id'] == source
                 and stamp(link['sgo_start']) == starts)
        ref, valid_until, reason = None, None, None
        if exact:
            reference_record = dict(record, event=dict(record['event'], scheduled_start=event['starts_at']))
            ref, valid_until, reason = native_trading.reference(reference_record, link, references, at=at, paper=True)
        book = _retained_paper_book(row['book'])
        candidates[PREFIX + row['id']] = dict(record=record, game_link=link, book=book,
            reason=None if exact else link.get('reason') or 'sgo_schedule_revision_mismatch',
            reference=ref, reference_reason=reason, reference_valid_until=(valid_until.isoformat() if valid_until else None),
            catalog_snapshot_id=row['snapshot_id'],
            catalog_committed_at=(row['published_at'].isoformat() if row['published_at'] is not None else None),
            terms=row.get('terms', book))
    return candidates


def prepare(candidates, *, cutoff, enabled, native_capture=False):
    """Use the exact same market read and side validation as the frozen policy."""
    novig, exchanges, prophetx = {}, {}, set()
    for key, candidate in candidates.items():
        book = candidate['terms']
        venue = book['venue']
        if candidate['reason'] or not enabled(venue):
            continue
        if venue == 'prophetx':
            prophetx.add(book['event_id'])
        elif venue == 'novig':
            contract = book['contract']
            identity = {field: book[field] for field in ('event_id', 'market_id', 'outcome_id', 'opposite_outcome_id')}
            subjects = (candidate['record']['event'].get('native_role_evidence') or {}).get('subjects') or {}
            if set(subjects) != {'home', 'away'}:
                candidate['reason'] = 'novig_subject_roles_unverified'
                continue
            identity.update(available=True, phase='scheduled', phase_verified=True,
                starts_at=contract['starts_at'], league=contract['league'], family=contract['family'],
                selected_side=contract['selected_side'], signed_line=contract['signed_line'],
                subject_role_anchors=[dict(home_subject=subjects['home'], away_subject=subjects['away'])],
                identity_receipts=book['identity_receipts'], revision=book.get('binding_revision'),
                binding_method=book.get('binding_method'))
            novig[key] = identity, None
        elif book.get('route') and book.get('terms_valid_until') and stamp(book['terms_valid_until']) > cutoff:
            exchanges[key] = dict(book, reason=None, levels=[], receipts=[], complete=False)
            for field in ('received_at', 'source_at', 'sequence', 'valid_until', 'native_book'):
                exchanges[key].pop(field, None)
        elif native_capture and not _fresh_book(candidate['book'], at=cutoff, cutoff=cutoff):
            candidate['reason'] = (book.get('fee') or {}).get('reason') or 'native_terms_unavailable_at_cutoff'
    return novig, exchanges, prophetx


def _fresh_book(book, *, at, cutoff):
    received, expires = book.get('received_at'), book.get('valid_until')
    return bool(received and expires and stamp(received) <= at <= cutoff < stamp(expires)
                and (book.get('reason') in WITHDRAWALS
                     or not book.get('reason') and (book.get('levels') or book.get('complete'))))


def _polymarket_exclusion(candidate, binding, cutoff):
    reference_expires = candidate['reference_valid_until']
    if not candidate['reference']:
        return candidate['reference_reason'] or 'reference_exact_pair_unavailable'
    if not reference_expires or stamp(reference_expires) <= cutoff:
        return 'reference_stale'
    if reason := (binding.get('fee') or {}).get('reason'):
        return reason
    settlement = binding['contract'].get('settlement') or {}
    if not settlement.get('available'):
        return settlement.get('reason') or 'depth_settlement_unverified'
    return None


def reuse_polymarket(exchanges, candidates, synchronized, *, at, cutoff):
    """Reuse fresh exact books and schedule REST once per still-needed market."""
    reused, pending, exclusions = {}, {}, {}
    for key, binding in exchanges.items():
        if binding['venue'] != 'polymarket_us':
            pending[key] = binding
            continue
        candidate = candidates[key]
        prior = candidate['book']
        image = synchronized.get(key)
        if image and identity(image) == identity(binding) and _fresh_book(image, at=at, cutoff=cutoff):
            reused[key] = image
        elif (candidate['catalog_committed_at'] and stamp(candidate['catalog_committed_at']) <= at
              and identity(prior) == identity(binding)
              and all(prior.get(field) == binding.get(field) for field in (
                  'contract', 'fee', 'payout_usd', 'quantity_increment', 'quantity_minimum', 'price_bands'))
              and _fresh_book(prior, at=at, cutoff=cutoff)):
            reused[key] = prior
        else:
            exclusions[key] = _polymarket_exclusion(candidate, binding, cutoff)

    def priority(key):
        candidate = candidates[key]
        native_role = (candidate['record'].get('comparison_source_metadata') or {}).get('alternate')
        main = native_role is False or native_role is None and (candidate['reference'] or {}).get('main_line_evidence')
        return bool(exclusions[key]), not main, key

    eligible_markets = {exchanges[key]['market_id'] for key, reason in exclusions.items() if reason is None}
    for key in sorted(exclusions, key=priority):
        binding = exchanges[key]
        if binding['market_id'] in eligible_markets:
            pending[key] = binding
        else:
            reused[key] = dict(binding, reason=exclusions[key])
    return reused, pending


def _adopt_cutoff_book(prior, incoming, cutoff):
    if not prior.get('received_at'):
        return incoming
    if prior.get('reason') == STREAM_GAP and not prior.get('continuity_lost_at'):
        return prior
    book = adopt(prior, incoming)
    if (book is prior and prior['venue'] == 'kalshi' and not incoming.get('reason')
            and _fresh_book(incoming, at=cutoff, cutoff=cutoff)
            and stamp(incoming['received_at']) >= stamp(prior['received_at'])
            and stamp(prior['valid_until']) <= cutoff and identity(prior) == identity(incoming)
            and revision(prior) == revision(incoming)):
        # Dashboard publication preserves the original clock of unchanged
        # material. A separate, newer HTTP observation can prove it at T−10.
        before, after = clock(prior), clock(incoming)
        if before is not None and after is not None and before < after:
            return incoming
    return book


def _retained_paper_book(book):
    """Keep Dashboard-only confirmation from extending the current paper policy."""
    dashboard_fields = ('book_confirmation', 'identity_valid_until', 'fee_valid_until', 'depth_valid_until',
                        'phase_valid_until', 'continuity_lost_at', 'continuity_prior_valid_until')
    receipts = book.get('receipts') or ()
    tagged = any('subscription_id' in proof and proof.get('source') == PMUS_STREAM
                 for proof in receipts)
    if not tagged and not any(key in book for key in dashboard_fields):
        return book
    retained = {key: value for key, value in book.items() if key not in dashboard_fields}
    if tagged:
        retained['receipts'] = [
            {key: value for key, value in proof.items() if key not in ('subscription_id', 'runtime_id')}
            if proof.get('source') == PMUS_STREAM else proof for proof in receipts]
    if book.get('reason') == STREAM_GAP:
        prior = book.get('continuity_prior_valid_until')
        if not prior:
            if book.get('continuity_lost_at'):
                retained['continuity_lost_at'] = book['continuity_lost_at']
            return retained
        retained.update(reason=None, valid_until=prior)
    if book.get('book_confirmation') and book.get('reason') not in WITHDRAWALS:
        original = book.get('source_at')
        expires = (stamp(original) + timedelta(seconds=NATIVE_BOOK_MAX_AGE_SECONDS)
                   if original else stamp(book['received_at']))
        retained['valid_until'] = min(expires, stamp(book['valid_until'])).isoformat()
    return retained


def freeze(candidates, books, quotes, *, cutoff, gaps, enabled):
    """Keep the original observed book and clocks alongside its exact SGO audit."""
    output = {}
    for key, candidate in candidates.items():
        prior = _retained_paper_book(candidate['book'])
        venue = prior['venue']
        incoming = books.get(key)
        if incoming:
            incoming = _retained_paper_book({field: value for field, value in incoming.items() if not field.startswith('_')})
            if venue == 'novig':
                incoming.update(native_side=prior.get('native_side'), contract_id=key.removeprefix(PREFIX))
            book = _adopt_cutoff_book(prior, incoming, cutoff)
        else:
            book = prior
        reason = candidate['reason']
        if not enabled(venue):
            reason = 'source_paused'
        elif not reason and not book.get('reason') and not book.get('received_at'):
            reason = (incoming or {}).get('reason') or 'book_unobserved'
        elif not reason and not book.get('reason') and stamp(book['valid_until']) <= cutoff:
            reason = (incoming or {}).get('reason') or (
                'native_cutoff_book_not_adopted' if incoming and book is prior else 'stale')
        elif not reason and incoming and book is prior and prior.get('reason') == 'book_unobserved':
            reason = incoming.get('reason')
        ref = candidate['reference']
        ref_reason = candidate['reference_reason']
        if ref and stamp(candidate['reference_valid_until']) <= cutoff:
            ref, ref_reason = None, 'reference_stale'
        output[key.removeprefix(PREFIX)] = dict({k: v for k, v in candidate.items() if k != 'terms'}, book=book, reason=reason,
            reference=ref, reference_reason=ref_reason,
            sgo_comparison=native_trading.audit(candidate['record'], book, quotes) if not candidate['reason'] else [],
            book_committed_at=candidate['catalog_committed_at'] if book is prior else None,
            attempted_book_reason=incoming.get('reason') if incoming else None)
    for venue in VENUES:
        if not enabled(venue):
            gaps[venue] = 'source_paused'
        else:
            observations = [row['book'] for row in output.values() if row['book']['venue'] == venue]
            if not observations:
                gaps.setdefault(venue, 'official_occurrence_unobserved')
            elif all(book.get('reason') == STREAM_GAP for book in observations):
                gaps.setdefault(venue, STREAM_GAP)
    return dict(candidates=output, source_gaps=gaps)
