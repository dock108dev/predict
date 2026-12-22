"""Frozen Novig strategy inputs and exact, independent simulation confirmation."""

from fractions import Fraction as F

from psycopg.types.json import Jsonb

from app.comparison.cashflows import exact_wire
from app.comparison.execution_contract import expected
from app.comparison.experiment_depth_execution import evaluate_at_posted_profit, evaluate_current_net_win
from app.comparison.native_observation import revision as book_revision, terms_revision
from app.comparison.sgo_reference import OPPOSITE, american_probability, no_vig_probability
from app.storage.native_trading_dashboard import current_offers
from app.storage.pregame_clock import KICKOFF_TOLERANCE
from app.storage.pregame_quote_evidence import market_link
from app.storage.store import stamp
from . import paper_audit_storage

PAIRING_SECONDS = 30
QUOTE_KEYS = ('event_id', 'market_id', 'outcome_id', 'opposite_outcome_id', 'payout_usd')
REFERENCE_KEYS = ('side', 'line', 'price_american', 'source_at', 'received_at',
                  'input_id', 'input_revision', 'odd_id', 'receipt_sha256', 'state_revision',
                  'price_source_at', 'checked_at', 'checked_receipt_sha256',
                  'venue', 'opposing_odd_id', 'alternate', 'phase', 'partition', 'market',
                  'period', 'starts_at', 'available')
EXECUTION_AUDIT_VERSION = 'novig-price-audit-2'


def _quote_identity(book):
    contract = book['contract']
    return dict({name: book[name] for name in QUOTE_KEYS}, venue=book['venue'],
                family=contract['family'], period=contract['period'],
                side=contract['selected_side'], line=contract['signed_line'],
                native_start_at=contract['starts_at'])


def _book_observation(book):
    ask = (book.get('levels') or [{}])[0]
    return dict(revision=book_revision(book), ask_price=ask.get('price'),
                best_bid_price=book.get('selected_best_bid_probability'),
                available_best_ask_quantity=ask.get('quantity'),
                source_at=book.get('source_at'), received_at=book['received_at'],
                lifecycle_until=book.get('lifecycle_valid_until'), valid_until=book.get('valid_until'),
                fee_terms=book.get('fee'), fee_terms_revision=terms_revision(book),
                sequence=book.get('sequence'), receipt_id=book.get('receipt_id'),
                phase=book['contract'].get('phase') or book['contract'].get('event_status'),
                market_phase=book['contract'].get('market_status'),
                quantity_unit='native_contracts')


def reference_side(price):
    return {name: price.get(name) for name in REFERENCE_KEYS}


def _reference_url(reference, event_links):
    book = reference['book']
    if url := market_link(book, (event_links or {}).get(book)):
        return url
    urls = {market_link(book, price.get('bookmaker_market_link')) for price in reference['prices']}
    return next(iter(urls)) if len(urls) == 1 else None


def _decision_payload(db, row, ticket, offer, *, observed_at, decided_at):
    book, reference, contract = (offer[name] for name in ('book', 'reference', 'record'))
    event = contract['event']
    source = db.execute('''SELECT facts#>'{event_context,bookmaker_event_links}' AS links,
        facts#>>'{event_context,teams,home,name}' AS home, facts#>>'{event_context,teams,away,name}' AS away
        FROM public.current_sgo_event_frame
        WHERE event_id=%s AND (facts->>'starts_at')::timestamptz=%s
          AND received_order<=EXTRACT(EPOCH FROM %s::timestamptz)''',
        (reference['event_id'], row['starts_at'], observed_at)).fetchone() or {}
    names = {identity: name for name, identity in event.get('participants', {}).items()}
    config = row['config']
    decision = dict(
        version='novig-price-audit-1', variant=config['variant'], decision_at=decided_at.isoformat(),
        observed_at=observed_at.isoformat(), offer_id=offer['offer_id'], offer_revision=offer['snapshot_id'],
        source_event_id=row['source_event_id'], source_start_at=row['starts_at'].isoformat(),
        kickoff_at=row['decision_deadline'].isoformat(), league=row['league'],
        home=source.get('home') or names.get(event['home']),
        away=source.get('away') or names.get(event['away']),
        expected=expected(contract), market=_quote_identity(book), book=_book_observation(book),
        intended_native_quantity=ticket['evidence']['native_quantity'],
        modeled_fee_usd=ticket.get('fee_usd'), modeled_net_ev=ticket['ev'],
        cash_commitment_usd=ticket.get('cash_commitment_usd'),
        win_receipt_usd=ticket.get('returns', {}).get('win'), loss_receipt_usd=ticket.get('returns', {}).get('loss'),
        target_profit_usd=config['target_profit_usd'], minimum_ev=config['minimum_ev'],
        reference=dict(book=reference['book'], event_id=reference['event_id'], market=reference['market'],
                       selected_side=reference['selected_outcome'], fair_probability=reference['probability'],
                       selection_policy=reference.get('selection_policy'),
                       url=_reference_url(reference, source.get('links')),
                       prices=[reference_side(price) for price in reference['prices']]),
    )
    if offer.get('requires_execution_authority'):
        from . import execution_framework

        authority = offer['quote_authority']
        metrics = ticket['evidence']
        settings = execution_framework._latest_configuration(db, row['campaign_id'])
        adverse = settings['risk']['price_movement_limit'] if settings else None
        decision.update(
            version=EXECUTION_AUDIT_VERSION, sizing_basis='net_win',
            approved_limit_price=metrics['approved_limit_price'], effective_price=metrics['effective_price'],
            approved_adverse_price_movement=adverse,
            odds_minimum=config['odds_minimum'], odds_maximum=config['odds_maximum'],
            book_valid_until=metrics['book_valid_until'], reference_valid_until=metrics['reference_valid_until'],
            quote_expires_at=ticket['quote_expires_at'], quote_environment=authority['environment'],
            line_role=offer['line_role'],
            market_rules=contract['market_identity']['rules'],
            occurrence=offer['game_link'],
            source_book={key: value for key, value in book.items() if key != '_record'},
        )
        decision['reference'].update(
            reference_checked_at=(authority['reference_checked_at'].isoformat()
                                  if authority['reference_checked_at'] else None),
            conditioning=reference.get('conditioning'), candidate_probabilities=reference.get('candidate_probabilities'),
            qualifying_prices=[reference_side(price) for price in reference.get('required_input_prices', ())],
            confirmations=offer['reference_confirmations'],
        )
    if config['variant'] == 'post_only':
        decision['resting_intent'] = {name: ticket.get(name) for name in (
            'limit_price', 'fill_state', 'queue_state', 'book_bid', 'book_ask', 'quote_expires_at')}
    return decision


def freeze_decision(db, row, ticket, offer, *, observed_at, decided_at, candidate_plan=None):
    """Freeze exact evidence under the decision's transaction and storage budget."""
    decision = _decision_payload(db, row, ticket, offer, observed_at=observed_at, decided_at=decided_at)
    if candidate_plan is not None:
        from . import novig_paper_automation

        attempts = [dict(attempt) for attempt in candidate_plan['production_attempts']]
        alternates = []
        for ordinal, alternate, proof in candidate_plan['alternates']:
            if stamp(alternate['quote_expires_at']) <= decided_at:
                reason = 'offer_expired_before_freeze'
                attempts[ordinal - 1].update(reason=reason, authority=reason)
                continue
            source = novig_paper_automation.paper_source(proof['record'])
            source['reference_valid_until'] = alternate['evidence']['reference_valid_until']
            alternates.append(dict(ordinal=ordinal, ticket_id=alternate['id'], source_evidence=source,
                decision=_decision_payload(db, row, alternate, proof,
                                           observed_at=observed_at, decided_at=decided_at)))
        decision['candidate_set'] = dict(policy=row['config']['candidate_policy'], alternates=alternates,
            primary_ordinal=candidate_plan['primary_ordinal'], production_attempts=attempts)
    paper_audit_storage.store(db, row, ticket['id'], decided_at, decision)
    return decision


def _outcome_ev(probability, cash, win_receipt, loss_receipt):
    p, cost = F(probability), F(cash)
    return exact_wire((p * F(win_receipt) + (1 - p) * F(loss_receipt)) / cost - 1)


def simulate_submission(decision, offer, *, at, reason=None):
    """Observe exact top-level contents and model the order at the submission clock."""
    result = dict(captured_at=at.isoformat(), evidence_kind='coverage_gap', status='pass',
                  reason=reason, environment='production_book_simulated', attribution=[])
    if reason or offer is None:
        return dict(result, reason=reason or 'exact_novig_quote_unavailable')
    book = offer['book']
    market = _quote_identity(book)
    if market != decision['market']:
        return dict(result, reason='exact_novig_contract_changed', attribution=['line_mismatch'])
    observed = _book_observation(book)
    result.update(evidence_kind='observed_quote', book=observed, offer_revision=offer['snapshot_id'])
    changes = result['attribution']
    original = decision['book']
    if observed['ask_price'] is not None and F(observed['ask_price']) != F(original['ask_price']):
        changes.append('price_movement')
    if (original['available_best_ask_quantity'] is not None
            and (observed['available_best_ask_quantity'] is None
                 or F(observed['available_best_ask_quantity']) < F(original['available_best_ask_quantity']))):
        changes.append('depth_loss')
    if decision['variant'] == 'post_only':
        intent = decision['resting_intent']
        bid, ask = observed['best_bid_price'], observed['ask_price']
        result.update(limit_price=intent['limit_price'], fill_state='unknown', queue_state='unknown')
        if at >= stamp(intent['quote_expires_at']):
            return dict(result, reason='post_only_intent_expired')
        if bid is None or ask is None:
            return dict(result, reason='post_only_spread_unverified')
        if not F(bid) < F(intent['limit_price']) < F(ask):
            return dict(result, reason='post_only_limit_outside_current_spread')
        return dict(result, status='resting_intent', reason='fill_evidence_unknown')
    sizing = dict(at=at, target=decision['target_profit_usd'], expected=decision['expected'],
                  probability=decision['reference']['fair_probability'])
    odds_min, odds_max = F(1, 4), F(3, 4)
    if decision.get('version') == EXECUTION_AUDIT_VERSION:
        authority = offer['quote_authority']
        depth = evaluate_current_net_win(book, book_valid_until=authority['book_valid_until'], **sizing)
        result.update(production_execution_reason=authority['reason'])
        odds_min = american_probability(str(decision['odds_maximum']))
        odds_max = american_probability(str(decision['odds_minimum']))
    else:
        deadline = min(stamp(decision['kickoff_at']), stamp(market['native_start_at']),
                       stamp(offer['state']['ranked_until']))
        depth = evaluate_at_posted_profit(dict(book, valid_until=deadline.isoformat(), reason=None),
                                         fees_enabled=True, **sizing)
    ev, quantity = depth.get('modeled_net_ev'), depth.get('modeled_native_quantity')
    fee, win = depth.get('modeled_fee_usd'), depth.get('modeled_win_profit_usd')
    if observed['fee_terms_revision'] != original['fee_terms_revision'] or (
            fee is not None and decision['modeled_fee_usd'] is not None and F(fee) != F(decision['modeled_fee_usd'])):
        changes.append('fee_difference')
    qualifying = (depth.get('eligible') and ev is not None and F(ev) > F(decision['minimum_ev'])
                  and win is not None and F(win) >= F(decision['target_profit_usd'])
                  and odds_min <= F(depth['limit_price']) <= odds_max)
    reason = depth.get('reason') or ('ev_below_minimum' if ev is not None and F(ev) <= F(decision['minimum_ev'])
                                    else 'odds_outside_range')
    return dict(result, evidence_kind='simulated_fill' if qualifying else 'observed_quote',
                status='qualifies' if qualifying else 'pass', reason=None if qualifying else reason,
                intended_native_quantity=quantity, modeled_fee_usd=fee, modeled_net_ev=ev,
                win_profit_usd=win, max_supported_net_win_usd=depth['at_price_liquidity'].get('total_net_win_profit_usd'))


def observe_submission(db, decision, *, at):
    if at >= stamp(decision['kickoff_at']):
        return simulate_submission(decision, None, at=at, reason='pregame_window_closed')
    kickoff = db.execute('''SELECT starts_at FROM public.pregame_clock
        WHERE (source_event_id,source_starts_at)=(%s,%s)''',
        (decision['source_event_id'], decision['source_start_at'])).fetchone()
    if kickoff and kickoff['starts_at'] != stamp(decision['kickoff_at']):
        return simulate_submission(decision, None, at=at, reason='occurrence_rescheduled')
    rows = current_offers(db, ids=[decision['offer_id']], at=at,
        games=[(decision['source_event_id'], stamp(decision['source_start_at']))],
        paper=True, observed=True, exact=True)
    if not rows:
        return simulate_submission(decision, None, at=at)
    offer = rows[0]
    state = offer['state']
    if state['game_closed'] or state['outside_window']:
        return simulate_submission(decision, None, at=at, reason='pregame_window_closed')
    if state['schedule_changed']:
        return simulate_submission(decision, None, at=at, reason='occurrence_rescheduled')
    if not state['fresh']:
        return simulate_submission(decision, None, at=at, reason=state['book_reason'] or 'exact_novig_offer_withdrawn')
    if not offer['book'] or offer['book']['venue'] != 'novig':
        return simulate_submission(decision, None, at=at)
    return simulate_submission(decision, offer, at=at)


def compare_sportsbook(decision, capture, *, tolerance_seconds):
    """Attribute independent reference movement only after exact pair and clock checks."""
    result = dict(capture, tolerance_seconds=tolerance_seconds, attribution=[])
    if capture['status'] != 'observed':
        return result
    decision_clock = stamp(decision['observed_at'])
    capture_clock = stamp(capture['captured_at'])
    skew = (capture_clock - decision_clock).total_seconds()
    reference_kickoff = stamp(decision['source_start_at'])
    direct_kickoff = stamp(capture['kickoff_at'])
    schedule_offset = direct_kickoff - reference_kickoff
    earliest_kickoff = min(reference_kickoff, direct_kickoff, stamp(decision['kickoff_at']))
    late = abs(skew) > tolerance_seconds or max(decision_clock, capture_clock) >= earliest_kickoff
    market, reference = decision['market'], decision['reference']
    source_skews = {price['side']: (capture_clock - stamp(price['source_at'])).total_seconds()
                    for price in reference['prices'] if price.get('source_at')}
    result.update(pairing_seconds=skew, pairing_status='late' if late else 'within_tolerance',
                  reference_source_skew_seconds=source_skews)
    identity = (capture['book'] == reference['book'] and capture['event_id'] == reference['event_id']
                and capture['family'] == market['family'] and capture['period'] == market['period'])
    if not identity:
        return dict(result, status='coverage_gap', reason='sportsbook_contract_unverified')
    result.update(schedule_offset_seconds=schedule_offset.total_seconds(),
                  schedule_tolerance_seconds=KICKOFF_TOLERANCE.total_seconds())
    if abs(schedule_offset) > KICKOFF_TOLERANCE:
        return dict(result, status='coverage_gap', reason='sportsbook_schedule_mismatch')
    side = market['side']
    prices = {price['side']: price for price in capture['prices']}
    if len(capture['prices']) != 2 or set(prices) != {side, OPPOSITE[side]}:
        return dict(result, status='coverage_gap', reason='sportsbook_pair_unverified')
    wanted = {price['side']: price for price in reference['prices']}
    observed_lines = {s: None if p['line'] is None else F(p['line']) for s, p in prices.items()}
    expected_lines = {s: None if p['line'] is None else F(p['line']) for s, p in wanted.items()}
    if observed_lines != expected_lines:
        return dict(result, status='line_mismatch', attribution=['line_mismatch'])
    if late:
        return dict(result, status='coverage_gap', reason='sportsbook_capture_late')
    new = {s: american_probability(p['price_american']) for s, p in prices.items()}
    probability = no_vig_probability(new[side], new[OPPOSITE[side]])
    changes = (['reference_price_difference'] if any(
        value != american_probability(wanted[s]['price_american']) for s, value in new.items()) else [])
    cash, win, loss = (decision.get(name) for name in ('cash_commitment_usd', 'win_receipt_usd', 'loss_receipt_usd'))
    ev = _outcome_ev(probability, cash, win, loss) if all(value is not None for value in (cash, win, loss)) else None
    return dict(result, status='paired', fair_probability=exact_wire(probability), modeled_net_ev=ev,
                attribution=changes)


def read_audit(db, campaign_id, ticket_id):
    """Read only retained evidence. Working books cannot substitute for a missing stage."""
    row = db.execute('''SELECT d.*,s.payload AS dispatch,r.payload AS reference,(r.screenshot IS NOT NULL) AS screenshot_available
        FROM public.paper_price_audit_decision d
        JOIN public.visible_paper_campaign c ON c.id=d.campaign_id
        LEFT JOIN public.paper_price_audit_dispatch s USING (campaign_id,ticket_id)
        LEFT JOIN public.paper_price_audit_sportsbook r USING (campaign_id,ticket_id)
        WHERE (d.campaign_id,d.ticket_id)=(%s,%s)''', (campaign_id, ticket_id)).fetchone()
    if row is None:
        return None

    return project_audit(paper_audit_storage.hydrate(db, row))


def project_audit(row):
    """Apply the same comparison to a single ledger audit or a report row."""
    decision = row['payload']
    dispatch = row['dispatch'] or dict(status='pending')
    direct = row['reference'] or dict(status='pending' if decision['variant'] == 'win_25' else 'not_sampled')
    saved_direct = None
    if (direct.get('reason') == 'sportsbook_schedule_mismatch'
            and 'schedule_tolerance_seconds' not in direct and row['screenshot_available']):
        # Earlier audits saved the verified pair before rejecting unequal
        # kickoff clocks. Reapply comparison to that evidence at read time.
        saved_direct = direct
        direct = compare_sportsbook(decision, dict(saved_direct, status='observed', reason=None),
                                   tolerance_seconds=saved_direct['tolerance_seconds'])
    direct = dict(direct, screenshot_available=row['screenshot_available'])
    return dict(campaign_id=row['campaign_id'], game_id=row['game_id'], schedule_id=row['schedule_id'],
                ticket_id=row['ticket_id'], decided_at=row['decided_at'].isoformat(),
                decision_quote=decision, simulated_submission=dispatch, direct_sportsbook=direct,
                **({'original_direct_sportsbook': saved_direct} if saved_direct is not None else {}),
                attribution=sorted(set(dispatch.get('attribution', []) + direct.get('attribution', []))))


def read_screenshot(db, campaign_id, ticket_id):
    row = db.execute('''SELECT s.payload->>'screenshot_content_type' AS mime,screenshot
        FROM public.paper_price_audit_sportsbook s
        JOIN public.visible_paper_campaign c ON c.id=s.campaign_id
        WHERE (campaign_id,ticket_id)=(%s,%s) AND screenshot IS NOT NULL''',
        (campaign_id, ticket_id)).fetchone()
    return (row['mime'], bytes(row['screenshot'])) if row else None


def pending(db, table, *, baseline=False):
    if table not in ('dispatch', 'sportsbook'):
        raise ValueError('Unknown price audit stage.')
    # LIMIT bounds one poll under a simultaneous slate. The oldest awaiting
    # exact decision remains visible after collector restarts.
    rows = db.execute(f'''SELECT d.campaign_id,d.ticket_id,d.payload
        FROM public.paper_price_audit_decision d
        WHERE (%s=false OR d.payload->>'variant'='win_25') AND NOT EXISTS (
            SELECT 1 FROM public.paper_price_audit_{table} s
            WHERE (s.campaign_id,s.ticket_id)=(d.campaign_id,d.ticket_id))
        ORDER BY d.decided_at,d.ticket_id LIMIT 8''', (baseline,)).fetchall()
    return [paper_audit_storage.hydrate(db, row) for row in rows]


def save_stage(db, stage, pending_row, captured_at, payload, screenshot=None):
    values = (pending_row['campaign_id'], pending_row['ticket_id'], captured_at, Jsonb(payload))
    if stage == 'dispatch':
        db.execute('''INSERT INTO public.paper_price_audit_dispatch VALUES (%s,%s,%s,%s)
            ON CONFLICT DO NOTHING''', values)
    elif stage == 'sportsbook':
        db.execute('''INSERT INTO public.paper_price_audit_sportsbook VALUES (%s,%s,%s,%s,%s)
            ON CONFLICT DO NOTHING''', (*values, screenshot))
    else:
        raise ValueError('Unknown price audit stage.')
