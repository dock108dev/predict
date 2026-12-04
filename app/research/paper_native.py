"""Paper tickets projected from a cutoff-bound official native book."""

from collections import Counter
from fractions import Fraction as F

from app.comparison import execution_contract
from app.comparison.experiment_depth_execution import evaluate_official, official_offer as original_offer, size_official
from app.comparison.pregame_reference import target as reference_target
from app.storage.store import hashed

from .ev_movement import exact_bet_identity

RETENTION_POLICY = 'official-native-win25-retention-2'


def _within_odds_band(price):
    return F(1, 4) <= F(price) <= F(3, 4)


def retained_candidates(evidence, target_at):
    """Keep each qualifier and one reviewed below-EV or complete shortage control per empty venue."""
    original = evidence['candidates']
    venues, kept, controls, failures = {}, {}, {}, {}
    for contract_id, candidate in sorted(original.items()):
        book = candidate['book']
        venue = book['venue']
        stats = venues.setdefault(venue, dict(observed_candidates=0, qualifying_candidates=0,
            retained_candidates=0, complete_book_candidates=0, full_size_in_band_candidates=0,
            control_contract_id=None, control_exclusion_reason=None, exclusions=Counter()))
        stats['observed_candidates'] += 1
        try:
            levels = book.get('levels') or ()
            observed_failure = candidate.get('reason') or book.get('reason')
            if observed_failure:
                result = dict(status='unknown', reason=observed_failure)
            elif levels and not _within_odds_band(levels[0]['price']):
                result = dict(status='outside_band', reason='native_odds_outside_band')
            else:
                result = evaluate_official(candidate, at=target_at, reference=candidate.get('reference'),
                                           target='25', minimum='1/25')
        except (ArithmeticError, KeyError, TypeError, ValueError):
            result = dict(status='unknown', reason='native_evidence_incomplete')
        if book.get('complete') is True and ('quoted_price' in result or result['status'] == 'confirmed_empty'):
            stats['complete_book_candidates'] += 1
        if result['status'] in ('full_size', 'below_ev_floor'):
            stats['full_size_in_band_candidates'] += 1
        if result.get('eligible') is True:
            kept[contract_id] = candidate
            stats['qualifying_candidates'] += 1
            stats['retained_candidates'] += 1
            continue
        reason = result.get('reason') or result['status']
        failures[contract_id] = venue, reason
        below_ev = result['status'] == 'below_ev_floor'
        if below_ev or (result['status'] == 'partial_size' and book.get('complete') is True):
            rank = (not below_ev, book.get('complete') is not True,
                    -F(result.get('modeled_net_ev') or 0), contract_id)
            if venue not in controls or rank < controls[venue]:
                controls[venue] = rank

    for venue, (_, _, _, contract_id) in sorted(controls.items()):
        stats = venues[venue]
        if stats['qualifying_candidates']:
            continue
        kept[contract_id] = original[contract_id]
        stats['retained_candidates'] += 1
        stats['control_contract_id'] = contract_id
        _, stats['control_exclusion_reason'] = failures.pop(contract_id)
    exclusions = Counter()
    for venue, reason in failures.values():
        venues[venue]['exclusions'][reason] += 1
        exclusions[reason] += 1
    return kept, dict(policy=RETENTION_POLICY, observed_candidates=len(original), retained_candidates=len(kept),
        qualifying_candidates=sum(stats['qualifying_candidates'] for stats in venues.values()),
        complete_book_venues=sorted(venue for venue, stats in venues.items() if stats['complete_book_candidates']),
        full_size_in_band_venues=sorted(venue for venue, stats in venues.items() if stats['full_size_in_band_candidates']),
        venues={venue: dict(stats, exclusions=dict(stats['exclusions'])) for venue, stats in venues.items()},
        exclusions=dict(exclusions))


def has_book_provenance(candidate, shadow, known_at):
    """Recognize cutoff-observed native receipts or a previously committed book."""
    book = candidate['book']
    clock = execution_contract.clock
    known = clock(known_at)
    if not book.get('received_at') or clock(book['received_at']) > known:
        return False
    sources = shadow.get('identity_receipts') or {}
    committed = candidate.get('book_committed_at')
    return bool(book.get('receipt_refs') or any(sources.get(ref, {}).get('source') == 'synchronized_native_book'
                for ref in book.get('identity_receipt_refs', ())) or committed and clock(committed) <= known)


def _line_role(record, reference, family, reference_line):
    source_role = (record.get('comparison_source_metadata') or {}).get('alternate')
    if isinstance(source_role, bool):
        return ('alternate' if source_role else 'main'), 'native_source'
    book = reference.get('main_line_reference_book')
    if book and reference.get('main_line_evidence') is True:
        return 'main', 'exact_reference_main'
    prices = reference.get('required_input_prices') or (
        reference.get('prices') if reference.get('book') == book else ())
    pair = [row for row in prices or () if book and row.get('venue') == book]
    sides = {'over', 'under'} if family == 'total' else {'home', 'away'}
    if (len(pair) == 2 and {row.get('side') for row in pair} == sides
            and all(row.get('alternate') is True and row.get('market') == family
                    and reference_target(family, row['side'], row['line']) == reference_line for row in pair)):
        return 'alternate', 'exact_reference_alternate'
    raise ValueError('native_line_role_unverified')


def _admit(candidate, contract_id, checkpoint, shadow, known_at):
    record, book, link = (candidate[key] for key in ('record', 'book', 'game_link'))
    if reason := candidate.get('reason') or book.get('reason'):
        raise ValueError(reason)
    if not has_book_provenance(candidate, shadow, shadow['known_at']):
        raise ValueError('native_book_provenance_unverified')
    source_event = checkpoint['snapshot'].get('source_event') or {}
    source_id = source_event.get('event_id')
    start = checkpoint['snapshot']['event']['scheduled_start']
    clock = execution_contract.clock
    if (link['status'] != 'matched' or not source_id or link.get('sgo_event_id') != source_id
            or not link.get('canonical_game_id') or clock(link['sgo_start']) != clock(start)
            or clock(record['event']['scheduled_start']) != clock(start)):
        raise ValueError('native_game_binding_unverified')

    expected = execution_contract.expected(record)
    source = record['quote']['source']
    if (expected['contract_id'] != contract_id or source['provider'] != book['venue']
            or record['quote']['venue'] != book['venue'] or any(
                source['native_' + key] != book[key] for key in ('event_id', 'market_id', 'outcome_id'))):
        raise ValueError('depth_native_identity_mismatch')
    reference = candidate.get('reference')
    if not reference or candidate.get('reference_reason'):
        raise ValueError(candidate.get('reference_reason') or 'reference_exact_pair_unavailable')
    family, side, line = expected['family'], expected['selected_side'], expected['signed_line']
    market = reference['market']
    saved_line = None if market['line'] is None else F(market['line'])
    if ((reference['event_id'], reference['selected_outcome'], market['family'], market['period'], saved_line)
            != (source_id, side, family, expected['period'], reference_target(family, side, line))):
        raise ValueError('native_reference_binding_unverified')
    at = clock(checkpoint['target_at'])
    prices = reference.get('required_input_prices') or reference.get('prices') or ()
    if (len(prices) < 2 or not candidate.get('reference_valid_until')
            or clock(candidate['reference_valid_until']) <= at
            or any(not clock(row['source_at']) <= clock(row['received_at']) <= known_at for row in prices)):
        raise ValueError('native_reference_timing_unverified')
    return _line_role(record, reference, family, saved_line)


def candidates(shadow, entry, checkpoint, policy, *, excluded_contracts=None):
    """Price exact official candidates and report reasons a candidate could not qualify."""
    from . import paper

    decisions = shadow['official_shadow']['candidates']
    at, game_id = checkpoint['target_at'], entry['game_id']
    checkpoint_id, policy_id = checkpoint['id'], hashed(policy)
    target, minimum = F(policy['target_profit_usd']), F(policy['minimum_ev'])
    known_at = execution_contract.clock(shadow['known_at'])
    tickets, exclusions = [], Counter()
    for index, (contract_id, candidate) in enumerate(sorted(decisions.items())):
        try:
            role, role_basis = _admit(candidate, contract_id, checkpoint, shadow, known_at)
            levels = candidate['book']['levels']
            if not levels:
                raise ValueError('confirmed_empty' if candidate['book']['complete'] else 'truncated')
            if not _within_odds_band(levels[0]['price']):
                raise ValueError('native_odds_outside_band')
            offer = original_offer(candidate)
            depth, sized = size_official(candidate, offer, at=at, game_key=game_id, target=target, minimum=minimum)
            if not depth['eligible']:
                raise ValueError(depth['reason'] or depth['status'])
            identity = exact_bet_identity(offer['record'], event_identity=game_id)
            equivalent = {key: value for key, value in identity.items()
                          if key not in ('id', 'provider', 'book', 'venue')}
            frozen_quote_id = hashed([checkpoint_id, shadow['id'], contract_id])
            fee = sized['fee']
            ev = F(sized['raw']['net_ev'])
            expected_profit = F(fee['committed_usd']) * ev
            depth.pop('modeled_fills', None)  # The sized calculation retains the exact fill trace.
            depth['contract_id'] = contract_id
            link = candidate['game_link']
            link = {key: link[key] for key in ('status', 'sgo_event_id', 'sgo_start', 'canonical_game_id')}
            side = identity['outcome']
            label = side.title() if identity['family'] == 'total' else sized['selection_label'] or side
            tickets.append(dict(id=hashed([policy_id, frozen_quote_id]), frozen_quote_id=frozen_quote_id,
                exact_bet_id=identity['id'], equivalent_bet_id=hashed(equivalent), game_id=game_id,
                checkpoint_id=checkpoint_id, decision_at=at, title=entry['title'], starts_at=entry['starts_at'],
                venue=identity['venue'], family=identity['family'], period=identity['period'], side=side,
                line=identity['line'], label=label, posted_odds=sized['display']['posted_odds'],
                probability=str(F(sized['reference']['probability'])), screen_ev=offer['calculation_payload']['raw']['net_ev'],
                ev=str(ev), stake_usd=paper.money(fee['committed_usd']), purchase_usd=paper.money(fee['purchase_usd']),
                cash_commitment_usd=fee['committed_usd'], kelly_budget_usd=None,
                expected_profit_usd=paper.money(expected_profit), expected_profit_exact_usd=str(expected_profit),
                fee_mode=dict(version=depth['version'], enabled=True,
                              assumption='Versioned public venue fees applied to modeled book fills.'),
                times=sized['times'], identity=identity, native_game_link=link, offer_index=index,
                grading=dict(state='unresolved', reason='results_integration_deferred', pnl_usd=None, released_at=None),
                sizing=sized['sizing'], depth=depth,
                portfolio_selection=dict(line_role=role, tier=role, line_role_basis=role_basis),
                witness=dict(original_offer=offer, sized_calculation=sized, native_contract_id=contract_id)))
        except (ArithmeticError, KeyError, TypeError, ValueError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else 'native_evidence_incomplete'
            exclusions[reason] += 1
            if excluded_contracts is not None:
                excluded_contracts[contract_id] = reason
    return tickets, dict(exclusions)
