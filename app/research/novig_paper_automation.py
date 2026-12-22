"""Execute newly committed Win $25 decisions against the signed Paper venue."""

from datetime import timedelta
from decimal import Decimal
from fractions import Fraction as F
from threading import Event
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
from psycopg.types.json import Jsonb

from app.collection.native_trading_identity import team_evidence
from app.collection.native_trading_novig import roles
from app.collection.novig_experiment_depth import (
    BOOK_FRESH_SECONDS, BOOK_LEVELS, CATALOG_FRESH_SECONDS, EVENT_FRESH_SECONDS, MARKETS_PATH,
    MARKET_TYPES, _outcomes, _price_quantity,
)
from app.comparison.experiment_depth_execution import evaluate_current_net_win
from app.comparison.sgo_native_binding import settlement_profile
from app.comparison.sgo_reference import american_probability
from app.diagnostics import failure
from app.normalization.names import name_key
from app.storage.native_trading_dashboard import current_offers
from app.storage.native_trading_quote import NOVIG_PRODUCTION_SOURCE
from app.storage.store import connect, hashed, now, stamp

from . import execution_framework as execution, result_scope
from .novig_paper_execution import NovigPaper, PAPER_ENVIRONMENT
from .paper_audit_storage import hydrate
from .paper_campaigns import novig_end_reason
from .paper_price_audit import EXECUTION_AUDIT_VERSION, _book_observation, _quote_identity
from .paper_report_stats import RESOLVED

CAMPAIGN = '2a43aff6ce9bd211f49e94174809a0860a7dacd081c9dbb3f506b8df4617c218'
POLICY = 'novig-final-ten-minutes-1'
VARIANT = 'win_25'
CANDIDATE_POLICY = 'recheck_above_floor_1'
POLL_SECONDS = 1


class Skip(ValueError):
    """The exact ticket cannot be submitted on Paper."""


def _clock():
    return stamp(now())


def activation_lock(db, campaign_id=CAMPAIGN, *, shared=False):
    kind = '_shared' if shared else ''
    db.execute(f'SELECT pg_advisory_xact_lock{kind}(hashtextextended(%s, 0))',
               ('execution-paper-stop:' + campaign_id,))


def lock_active_control(db):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended('execution-paper-calendar', 0))")


def _campaign(db, campaign_id=None):
    return db.execute('''SELECT c.id, c.payload, r.cutoff_at, a.activated_at, a.stopped_at
        FROM public.paper_campaign c LEFT JOIN public.paper_campaign_retirement r ON r.campaign_id=c.id
        LEFT JOIN public.novig_paper_activation a ON a.campaign_id=c.id
        WHERE c.payload->>'experiment_policy'=%s AND c.payload->>'variant'=%s
          AND (%s::text IS NULL OR c.id=%s) ORDER BY c.created_at DESC,c.id LIMIT 1''',
        (POLICY, VARIANT, campaign_id, campaign_id)).fetchone()


def carry_control_for_reset(db, prior_campaign_id, next_campaign_id, *, at):
    for identity in (prior_campaign_id, next_campaign_id):
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', ('execution-config:' + identity,))
    prior = _campaign(db, prior_campaign_id)
    config = execution._latest_configuration(db, prior_campaign_id)
    if config is None:
        return
    identity = hashed(['execution_configuration', next_campaign_id, 1])
    db.execute('''INSERT INTO public.execution_configuration(id,campaign_id,version,strategy,risk)
        VALUES (%s,%s,1,%s,%s)''', (identity, next_campaign_id,
                                    Jsonb(execution._campaign_strategy(db, next_campaign_id)), Jsonb(config['risk'])))
    stopped = prior['stopped_at'] or db.execute('''SELECT EXISTS(
        SELECT 1 FROM public.execution_control control JOIN public.execution_configuration config
        ON config.id=control.configuration_id WHERE config.campaign_id=%s AND control.environment=%s
        AND control.stopped) stopped''', (prior_campaign_id, PAPER_ENVIRONMENT)).fetchone()['stopped']
    if stopped:
        db.execute('''INSERT INTO public.execution_control(configuration_id,environment,stopped)
            VALUES (%s,%s,true)''', (identity, PAPER_ENVIRONMENT))
    if stopped or prior['activated_at']:
        db.execute('''INSERT INTO public.novig_paper_activation(campaign_id,activated_at,stopped_at)
            VALUES (%s,%s,%s)''', (next_campaign_id, at if not stopped else None, at if stopped else None))


def _cutoff(campaign):
    expiry = stamp(campaign['payload']['expires_at'])
    return min(expiry, campaign['cutoff_at'] or expiry)


def control(db):
    row = _campaign(db)
    if not row:
        return None
    at = _clock()
    state = ('expired' if at >= _cutoff(row) else 'stopped' if row['stopped_at']
             else 'active' if row['activated_at'] else 'inactive')
    return dict(campaign_id=row['id'], state=state, cutoff_at=_cutoff(row).isoformat(),
                activated_at=row['activated_at'].isoformat() if row['activated_at'] else None,
                stopped_at=row['stopped_at'].isoformat() if row['stopped_at'] else None)


def change_control(db, action):
    from app.collection.current_policy import novig_only
    if action != 'stop' and novig_only():
        raise ValueError('Novig Paper is stopped during read-only comparison.')
    with db.transaction():
        lock_active_control(db)
        row = _campaign(db)
        if not row:
            raise ValueError('The saved Win $25 strategy is unavailable.')
        campaign_id = row['id']
        activation_lock(db, campaign_id)
        config = execution._latest_configuration(db, campaign_id)
        if not config:
            raise ValueError('The saved Win $25 strategy is unavailable.')
        at = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
        if action == 'activate':
            strategy = row['payload']
            if (strategy.get('experiment_policy') != POLICY or strategy.get('variant') != VARIANT
                    or F(strategy['target_profit_usd']) != 25 or F(strategy['minimum_ev']) != F(3, 100)
                    or not stamp(strategy['activation_at']) <= at < _cutoff(row)):
                raise ValueError('The Win $25 campaign is outside its saved activation window.')
            if execution._connection(db, config['id'], PAPER_ENVIRONMENT)['stopped'] or row['stopped_at']:
                raise ValueError('Novig Paper is stopped for this campaign.')
            # Parse the scoped signing key before persisting an activation.
            NovigPaper()
            db.execute('''INSERT INTO public.novig_paper_activation(campaign_id,activated_at)
                VALUES (%s,%s) ON CONFLICT DO NOTHING''', (campaign_id, at))
        elif action == 'stop':
            execution.stop(db, config['id'], PAPER_ENVIRONMENT)
            db.execute('''INSERT INTO public.novig_paper_activation(campaign_id,activated_at,stopped_at)
                VALUES (%s,NULL,%s) ON CONFLICT (campaign_id) DO UPDATE
                SET stopped_at=COALESCE(novig_paper_activation.stopped_at,EXCLUDED.stopped_at)''',
                (campaign_id, at))
        else:
            raise ValueError('Choose Activate or Stop for Novig Paper.')
        return control(db)


def paper_source(record):
    event = record['event']
    labels = {identity: name for name, identity in event.get('participants', {}).items()}
    proof = event.get('native_role_evidence') or {}
    schedule = proof.get('schedule_matchup') or {}
    schedule_roles = {side: schedule.get(side) for side in ('home', 'away')}
    return dict(sportradar_id=event.get('shared_provider_ids', {}).get('sportradar_match_urn'),
                roles={side: event[side] for side in ('home', 'away')},
                labels={side: labels.get(event[side]) for side in ('home', 'away')},
                subjects=proof.get('subjects'),
                **({'schedule_roles': schedule_roles} if all(schedule_roles.values()) else {}),
                market_rules=record['market_identity']['rules'])


def enqueue(db, row, ticket, offer, *, decided_at):
    """Write the handoff in the immutable decision's transaction."""
    record = offer['record']
    evidence = paper_source(record)
    evidence['reference_valid_until'] = ticket['evidence']['reference_valid_until']
    identity = evidence['sportradar_id'] or record['event']['id']
    db.execute('''INSERT INTO public.novig_paper_work(campaign_id,ticket_id,game_id,match_key,source_evidence)
        SELECT campaign_id,%s,%s,%s,%s FROM public.novig_paper_activation
        WHERE campaign_id=%s AND activated_at<%s AND stopped_at IS NULL
        ON CONFLICT DO NOTHING''', (ticket['id'], row['game_id'],
                                  f"{row['league']}:{identity}", Jsonb(evidence),
                                  row['campaign_id'], decided_at))


def _compatible_participant_roles(source_roles, paper_roles):
    return all(
        source_roles[side] == paper_roles[side]
        or source_roles[side].startswith('novig:team:')
        or paper_roles[side].startswith('novig:team:')
        for side in ('home', 'away')
    )


def _participant_basis(source, canonical, labels, subjects):
    if canonical == source['roles']:
        return 'same_role_id'
    if not _compatible_participant_roles(source['roles'], canonical):
        return None
    if source.get('subjects') == subjects:
        return 'same_subject_ids'
    # The event already shares one typed Sportradar identity, league and
    # kickoff. The catalog independently binds each label to its ordered
    # role. Subject IDs can differ across Novig environments.
    source_labels = source.get('labels') or {}
    pair = [name_key(source_labels.get(side) or '') for side in ('home', 'away')]
    if all(pair) and pair[0] != pair[1] and pair == [name_key(labels[side]) for side in ('home', 'away')]:
        return 'same_ordered_team_labels'
    return None


def _participant_catalog_aliases(people, event_id, subjects):
    items = people.get('items') if isinstance(people, dict) else None
    if (not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict)
            or people.get('next') is not None):
        return None
    entry = items[0]
    if (entry.get('eventId') != event_id
            or entry.get('homeCompetitorId') != subjects['home']
            or entry.get('awayCompetitorId') != subjects['away']):
        return None
    competitors = entry.get('competitors')
    if not isinstance(competitors, list) or len(competitors) != 2:
        return None
    aliases = {}
    for competitor in competitors:
        if not isinstance(competitor, dict):
            return None
        identity, name = competitor.get('competitorId'), competitor.get('name')
        if identity not in subjects.values() or not isinstance(name, str) or not name_key(name):
            return None
        names = (name, competitor.get('shortName'), competitor.get('symbol'))
        aliases[identity] = dict(name=name, labels=sorted({name_key(label) for label in names
                                                         if isinstance(label, str) and label.strip()}))
    if aliases.keys() != set(subjects.values()):
        return None
    home, away = aliases[subjects['home']], aliases[subjects['away']]
    if set(home['labels']).intersection(away['labels']):
        return None
    return dict(home=home, away=away)


def _participant_catalog_basis(source, canonical, labels, aliases, start):
    if not aliases or any(name_key(labels[side]) not in aliases[side]['labels'] for side in ('home', 'away')):
        return None
    source_labels = source.get('labels') or {}
    if all(name_key(source_labels.get(side) or '') in aliases[side]['labels'] for side in ('home', 'away')):
        return 'same_ordered_paper_catalog_aliases'
    # Production may have an independently validated full-name schedule
    # binding even when market labels abbreviate both environments differently.
    schedule = source.get('schedule_roles')
    if (not schedule or schedule['home'] == schedule['away']
            or not _compatible_participant_roles(source['roles'], schedule)
            or not _compatible_participant_roles(schedule, canonical)):
        return None
    paper_roles = {side: team_evidence(aliases[side]['name'], None, 'NCAAB', 'novig', start)['canonical']
                   for side in ('home', 'away')}
    if paper_roles == schedule:
        return 'same_ordered_catalog_team_ids'
    return None


def _match(event, market, decision, source, subjects, at):
    expected = decision['expected']
    family, side = expected['family'], expected['selected_side']
    line = F(expected['signed_line']) if expected['signed_line'] is not None else None
    if (market['marketType'] != MARKET_TYPES[family] or market['eventId'] != event['eventId']
            or market.get('period', 'full_game') != 'full_game'):
        return None
    members = market['outcomes']
    want = {'home': 'HOME', 'away': 'AWAY', 'over': 'OVER', 'under': 'UNDER'}[side]
    selected = [outcome for outcome in members if outcome.get('side') == want]
    if len(members) != 2 or len(selected) != 1:
        return None
    selected = selected[0]
    other = next(outcome for outcome in members if outcome is not selected)
    if family != 'total' and selected.get('subjectId') != subjects[side]:
        return None
    if other.get('side') != {'HOME': 'AWAY', 'AWAY': 'HOME', 'OVER': 'UNDER', 'UNDER': 'OVER'}[want]:
        return None
    profile = settlement_profile(decision['league'], family, line, market.get('voids'))
    if not profile['available'] or hashed(profile) != source['market_rules']:
        return None
    binding = dict(family=family, selected_side=side, signed_line=expected['signed_line'],
                   starts_at=expected['starts_at'], available=True, phase='scheduled', phase_verified=True,
                   outcome_id=selected['outcomeId'], opposite_outcome_id=other['outcomeId'],
                   subject_role_anchors=[{side + '_subject': subject for side, subject in subjects.items()}])
    try:
        _outcomes(market, binding, at)
    except (ArithmeticError, KeyError, TypeError, ValueError):
        return None
    return binding


def resolve_paper(adapter, decision, source, evidence):
    expected = decision['expected']
    proof = source['sportradar_id']
    if (not isinstance(proof, str) or not proof.startswith('sr:match:')
            or not proof.removeprefix('sr:match:').isdigit()
            or expected['period'] != 'full_game' or decision['market']['payout_usd'] != '1/100'):
        raise Skip('paper_source_identity_unverified')
    start = stamp(expected['starts_at'])
    start_ms = int(start.timestamp() * 1000)
    candidates = [item for item in adapter.events(league=decision['league'], start_ms=start_ms)
                  if item.get('league') == decision['league'] and item.get('startsTs') == start_ms
                  and (item.get('ids') or {}).get('sr') == proof and item.get('status') == 'OPEN_PREGAME']
    if len(candidates) != 1:
        raise Skip('paper_event_ambiguous' if candidates else 'paper_event_unavailable')
    event_id = str(UUID(candidates[0]['eventId']))
    event, event_receipt = adapter.fresh_publication('/v3/catalog/events/' + event_id, seconds=EVENT_FRESH_SECONDS)
    if (event['eventId'] != event_id or event['league'] != decision['league'] or event['startsTs'] != start_ms
            or event['status'] != 'OPEN_PREGAME' or (event.get('ids') or {}).get('sr') != proof):
        raise Skip('paper_event_changed')
    evidence.update(event_id=event_id, sportradar_id=proof, starts_at=start.isoformat(), event_receipt=event_receipt)
    markets = {m['marketId']: m for m in adapter.event_markets(event_id)
               if m['eventId'] == event_id and m['startsTs'] == start_ms and m['status'] == 'OPEN'
               and m.get('period', 'full_game') == 'full_game'}
    try:
        canonical, labels, subjects = roles(markets, event['league'], start)
    except ValueError as error:
        if not markets:
            raise Skip('paper_exact_market_unavailable') from error
        raise Skip('paper_participant_roles_unverified') from error
    basis = _participant_basis(source, canonical, labels, subjects)
    participant_receipt = None
    if (not basis and event['league'] == 'NCAAB'
            and _compatible_participant_roles(source['roles'], canonical)):
        # The exact occurrence already shares league, kickoff and Sportradar ID.
        # The signed Paper catalog supplies aliases bound to its ordered market
        # subjects, including when the two environments give a team different IDs.
        people, participant_receipt = adapter.fresh_publication(
            '/v3/catalog/participants', seconds=EVENT_FRESH_SECONDS,
            query={'event': event_id, 'limit': 2},
        )
        aliases = _participant_catalog_aliases(people, event_id, subjects)
        evidence.update(participant_receipt=participant_receipt, participant_aliases=aliases,
                        participant_subjects=subjects, participant_labels=labels)
        basis = _participant_catalog_basis(source, canonical, labels, aliases, start)
    if not basis:
        raise Skip('paper_participant_roles_conflict')
    evidence.update(participant_basis=basis, participant_labels=labels, participant_subjects=subjects)
    matches = [(mid, binding) for mid, market in markets.items()
               if (binding := _match(event, market, decision, source, subjects, _clock()))]
    if len(matches) != 1:
        raise Skip('paper_market_ambiguous' if matches else 'paper_exact_market_unavailable')
    market_id, binding = matches[0]
    path = '/v3/catalog/markets/' + str(UUID(market_id))
    market, market_receipt = adapter.fresh_publication(path, seconds=CATALOG_FRESH_SECONDS)
    if market.get('marketId') != market_id or _match(
            event, market, decision, source, subjects, _clock()) != binding:
        raise Skip('paper_market_changed')
    evidence.update(market_id=market_id, outcome_id=binding['outcome_id'],
                    opposite_outcome_id=binding['opposite_outcome_id'],
                    participants=canonical, family=expected['family'],
                    period=expected['period'], side=expected['selected_side'], line=expected['signed_line'],
                    rules=source['market_rules'], fee_terms=market.get('fee'),
                    market_receipt=market_receipt)

    orderbook, book_receipt = adapter.fresh_publication(path + '/book', seconds=BOOK_FRESH_SECONDS,
                                                        query={'depth': BOOK_LEVELS})
    orders = orderbook['orders']
    if (orderbook['marketId'] != market_id or orders.keys() - {binding['outcome_id'], binding['opposite_outcome_id']}
            or type(orderbook['seq']) is not int or orderbook['seq'] < 0):
        raise Skip('paper_book_identity_unverified')
    asks = orders.get(binding['opposite_outcome_id'], [])
    seen, levels = set(), {}
    for order in asks:
        order_id = UUID(order['orderId'])
        if order_id in seen:
            raise Skip('paper_book_identity_unverified')
        seen.add(order_id)
        price, quantity = _price_quantity(order)
        levels[price] = levels.get(price, 0) + quantity
    receipts = (event_receipt, participant_receipt, market_receipt, book_receipt)
    expires = min(stamp(r['valid_until']) for r in receipts if r is not None)
    evidence.update(book_receipt=book_receipt, sequence=orderbook['seq'], book_valid_until=expires.isoformat(),
                    levels=[{'price': str(p), 'quantity': qty} for p, qty in sorted(levels.items())])
    return levels, expires


def paper_limit_plans(levels, terms, *, target, probability=None):
    """Price the full target at each worst limit, independent of authorization."""
    if not isinstance(terms, dict) or 'preGame' not in terms:
        raise Skip('paper_fee_terms_unverified')
    depth = 0
    for price in sorted(levels):
        depth += levels[price]
        limit = execution._limit_price(Decimal(price.numerator) / Decimal(price.denominator))
        try:
            fee = F(execution.modeled_fee(terms, 'OPEN_PREGAME', execution.max_fee_price(limit), 1))
        except (KeyError, TypeError, ValueError) as error:
            raise Skip('paper_fee_terms_unverified') from error
        unit = price * F(execution.NATIVE_PAYOUT) + fee
        gain = F(execution.NATIVE_PAYOUT) - unit
        effective_price = unit / F(execution.NATIVE_PAYOUT)
        quantity = -(-target // gain) if gain > 0 else None
        yield dict(limit=limit, quantity=quantity, depth=depth,
                   ev=None if probability is None else probability / effective_price - 1,
                   effective_price=effective_price, unit_fee_bound=fee,
                   fee_bound=quantity * fee if quantity is not None else None,
                   maximum_cash=quantity * unit if quantity is not None else None,
                   minimum_net_win=quantity * gain if quantity is not None else None)


def paper_plan_evidence(plan):
    return {key: str(value) if isinstance(value, (F, Decimal)) else value for key, value in plan.items()}


def _minimum_ev(decision, risk):
    return max(F(3, 100), F(decision['minimum_ev']), F(risk['minimum_ev'] or 0))


def full_size(levels, terms, decision, risk, *, evidence=None, current=None, order=None):
    """Use a conservative worst-price debit including one fee rounding per unit."""
    target = F(decision['target_profit_usd'])
    odds_min = american_probability(str(decision.get('odds_maximum', 300)))
    odds_max = american_probability(str(decision.get('odds_minimum', -300)))
    minimum = _minimum_ev(decision, risk)
    ceilings = [risk['per_order_budget'], risk['per_game_budget']]
    adverse = risk['price_movement_limit']
    if current is None:
        probability = F(decision['reference']['fair_probability'])
        original_limit = F(decision.get('approved_limit_price') or decision['book']['ask_price'])
        adverse = F(adverse or 0)
        if decision.get('version') == EXECUTION_AUDIT_VERSION:
            adverse = min(adverse, F(decision['approved_adverse_price_movement'] or 0))
        effective = F(decision['effective_price']) if decision.get('effective_price') is not None else None
        ceilings.append(decision['cash_commitment_usd'])
    else:
        probability, original_limit = F(current['fair_probability']), F(current['limit_price'])
        adverse = F(adverse) if adverse is not None else None
        effective = None
    ceiling = min((F(value) for value in ceilings if value is not None), default=None)
    if order is not None:
        order_limit = F(order['limit_price'])
        levels = {price: quantity for price, quantity in levels.items() if price <= order_limit}
        levels.setdefault(order_limit, 0)
    checked = []
    if evidence is not None:
        evidence['sizing'] = dict(basis='net_win', target_profit_usd=str(target), minimum_ev=str(minimum),
                                  dashboard_ev=decision.get('modeled_net_ev'), approved_limit=str(original_limit),
                                  adverse_price_movement=None if adverse is None else str(adverse), approved_effective_price=(
                                      None if effective is None else str(effective)),
                                  maximum_cash=None if ceiling is None else str(ceiling), paper_ev=None, limits_checked=checked)
    for plan in paper_limit_plans(levels, terms, target=target, probability=probability):
        if order is not None:
            if F(plan['limit']) != order_limit:
                continue
            quantity = order['native_quantity']
            unit = plan['effective_price'] * F(execution.NATIVE_PAYOUT)
            plan.update(quantity=quantity, maximum_cash=quantity * unit,
                        minimum_net_win=quantity * (F(execution.NATIVE_PAYOUT) - unit),
                        fee_bound=quantity * plan['unit_fee_bound'])
        saved = paper_plan_evidence(plan)
        checked.append(saved)
        if evidence is not None:
            evidence['sizing']['paper_ev'] = saved['ev']
        if not odds_min <= plan['limit'] <= odds_max:
            raise Skip('paper_odds_outside_range')
        if plan['ev'] <= minimum:
            raise Skip('paper_ev_at_or_below_minimum')
        if plan['quantity'] is None or plan['minimum_net_win'] < target:
            raise Skip('paper_net_win_unavailable')
        if adverse is not None and F(plan['limit']) > original_limit + adverse:
            raise Skip('paper_price_movement_limit')
        if not adverse and effective is not None and plan['effective_price'] > effective:
            raise Skip('paper_effective_price_worse')
        if ceiling is not None and plan['maximum_cash'] > ceiling:
            raise Skip('paper_cost_ceiling')
        if plan['depth'] >= plan['quantity']:
            return dict(saved, limit=plan['limit'])
    raise Skip('paper_insufficient_depth')


def _reference_basis(prices):
    """Compare contribution, role and prices independently of confirmation clocks."""
    fields = ('venue', 'input_id', 'odd_id', 'opposing_odd_id', 'side', 'line', 'price_american', 'alternate',
              'phase', 'starts_at', 'partition', 'market', 'period', 'available')
    return {tuple(price.get(key) for key in fields) for price in prices}


def _exact_production_sequence(book):
    sequence = book.get('sequence')
    if book.get('catalog_only') or type(sequence) is not int or sequence < 0:
        return None
    path = f"{MARKETS_PATH}/{book['market_id']}/book"
    if any(receipt.get('source') == NOVIG_PRODUCTION_SOURCE and receipt.get('status') == 200
           and receipt.get('path') == path and receipt.get('sequence') == sequence
           for receipt in book.get('receipts') or ()):
        return sequence
    return None


def _reprices(item):
    return item.get('candidate_policy') == CANDIDATE_POLICY


def _production_confirmed(offer, decision, at, evidence, *, risk=None, sequence_floor=None):
    state, book = offer['state'], offer['book']
    frozen_book = decision['source_book']
    if (state['game_closed'] or state['outside_window'] or state['schedule_changed'] or not state['active']
            or not book or _quote_identity(book) != decision['market']
            or offer['record']['market_identity']['rules'] != decision['market_rules']
            or book['contract']['settlement'] != frozen_book['contract']['settlement']):
        raise Skip('paper_source_market_changed')

    authority = offer['quote_authority']
    current = offer['reference']
    saved = decision['reference']
    if evidence is not None:
        evidence['production_confirmed'] = dict(
            observed_at=at.isoformat(), revision=offer['snapshot_id'], book=_book_observation(book),
            reason=authority['reason'],
            **{key: value.isoformat() if value is not None else None for key, value in authority.items()
               if key in ('book_valid_until', 'reference_valid_until', 'reference_checked_at')},
        )
    reason = authority['reason']
    if reason == 'native_book_confirmation_expired':
        raise Skip('paper_source_book_stale')
    if reason == 'reference_stale':
        raise Skip('paper_reference_stale')
    if (not current or any(current.get(key) != saved[key] for key in ('event_id', 'market', 'selection_policy'))
            or current['selected_outcome'] != saved['selected_side']):
        raise Skip('paper_reference_changed')
    if risk is None and (current.get('book') != saved['book']
            or F(current['probability']) != F(saved['fair_probability'])
            or _reference_basis(current['prices']) != _reference_basis(saved['prices'])
            or _reference_basis(current.get('required_input_prices', ())) != _reference_basis(saved['qualifying_prices'])):
        raise Skip('paper_reference_changed')
    if not authority['eligible']:
        if reason and reason.startswith('reference_'):
            raise Skip('paper_reference_unverified')
        raise Skip('paper_source_execution_unavailable')

    approved_sequence = max((value for value in (_exact_production_sequence(frozen_book), sequence_floor)
                             if value is not None), default=None)
    current_sequence = _exact_production_sequence(book)
    if approved_sequence is not None and current_sequence is not None and current_sequence < approved_sequence:
        if evidence is not None:
            evidence['production_confirmed']['approved_book_sequence'] = approved_sequence
        raise Skip('paper_source_book_sequence_regressed')

    book_until = authority['book_valid_until']
    # Same sequence may renew unchanged economics only with a newer admitted receipt.
    if stamp(book['received_at']) <= stamp(decision['book']['received_at']):
        book_until = min(book_until, stamp(decision['book_valid_until']))
    if at >= book_until:
        raise Skip('paper_source_book_stale')
    reference_until = authority['reference_valid_until']
    if authority['reference_checked_at'] <= stamp(saved['reference_checked_at']):
        reference_until = min(reference_until, stamp(decision['reference_valid_until']))
    if at >= reference_until:
        raise Skip('paper_reference_stale')
    probability = F(current['probability'])
    latest = evaluate_current_net_win(book, at=at, target=decision['target_profit_usd'],
                                      probability=str(probability), expected=decision['expected'],
                                      book_valid_until=book_until)
    if evidence is not None:
        evidence['production_confirmed'].update(
            modeled_net_ev=latest.get('modeled_net_ev'), size_status=latest['size_status'],
            modeled_native_quantity=latest.get('modeled_native_quantity'),
            fair_probability=str(probability), limit_price=latest.get('limit_price'),
            verified_book_sequence=current_sequence,
        )
    if risk is not None:
        if not latest['full_size_supported']:
            raise Skip('paper_source_depth_unavailable')
        odds_min = american_probability(str(decision.get('odds_maximum', 300)))
        odds_max = american_probability(str(decision.get('odds_minimum', -300)))
        if not odds_min <= F(latest['limit_price']) <= odds_max:
            raise Skip('paper_source_odds_outside_range')
        if not latest['eligible'] or F(latest['modeled_net_ev']) <= _minimum_ev(decision, risk):
            raise Skip('paper_source_ev_at_or_below_minimum')
        if evidence is not None:
            evidence['production_confirmed']['reference'] = current
        return min(book_until, reference_until)
    if F(book['levels'][0]['price']) != F(decision['approved_limit_price']):
        raise Skip('paper_source_price_changed')
    if (not latest['full_size_supported'] or F(latest.get('available_native_quantity') or 0)
            < F(decision['intended_native_quantity'])):
        raise Skip('paper_source_depth_unavailable')
    if (not latest['eligible'] or F(latest['modeled_net_ev']) < F(decision['modeled_net_ev'])
            or F(latest['modeled_stake_usd']) > F(decision['cash_commitment_usd'])):
        raise Skip('paper_source_economics_changed')
    return min(book_until, reference_until)


def _authority(db, item, *, evidence=None, sequence_floor=None):
    """Read the current occurrence and the exact frozen reference basis."""
    at = _clock()
    decision = item['payload']
    campaign_id = item['campaign_id']
    campaign = _campaign(db, campaign_id)
    if not campaign or campaign['stopped_at']:
        raise Skip('paper_stopped')
    if not campaign['activated_at'] or item['decided_at'] <= campaign['activated_at']:
        raise Skip('paper_outside_activation')
    if _reprices(item) and campaign['payload'].get('candidate_policy') != CANDIDATE_POLICY:
        raise Skip('paper_candidate_policy_unavailable')
    if reason := novig_end_reason(stamp(campaign['payload']['expires_at']), campaign['cutoff_at'], at):
        raise Skip(reason)
    if decision.get('version') != EXECUTION_AUDIT_VERSION or decision['quote_environment'] != 'production':
        raise Skip('paper_quote_authority_unpinned')
    source_id, source_start = decision['source_event_id'], stamp(decision['source_start_at'])
    kickoff = stamp(decision['kickoff_at'])
    game = db.execute('''SELECT g.schedule_id,g.state,e.scheduled_start,
            COALESCE(clock.starts_at,e.scheduled_start::timestamptz) AS kickoff
        FROM public.ev_experiment_game g
        JOIN public.current_event e ON (e.provider,e.native_event_id)=(g.provider,g.source_event_id)
        LEFT JOIN public.pregame_clock clock ON (clock.source_event_id,clock.source_starts_at)
             =(g.source_event_id,e.scheduled_start::timestamptz)
        WHERE g.id=%s AND g.source_event_id=%s''', (item['game_id'], source_id)).fetchone()
    if (not game or game['schedule_id'] != item['schedule_id'] or game['state'] == 'cancelled'
            or stamp(game['scheduled_start']) != source_start or game['kickoff'] != kickoff):
        raise Skip('paper_occurrence_rescheduled')
    if not item['target_at'] <= item['decided_at'] < kickoff:
        raise Skip('paper_outside_decision_window')
    runtime = db.execute('SELECT dispatch,global_stopped,paused_sources FROM public.data_runtime WHERE singleton').fetchone()
    if not runtime or not runtime['dispatch'] or runtime['global_stopped'] or 'novig' in runtime['paused_sources']:
        raise Skip('paper_collection_stopped')
    config = execution._latest_configuration(db, campaign_id)
    if config is None:
        raise Skip('paper_execution_settings_unavailable')
    risk = config['risk']
    if decision['market']['family'] not in risk['eligible_markets']:
        raise Skip('paper_market_outside_risk_settings')
    deadline = min(_cutoff(campaign), kickoff - timedelta(seconds=risk['pregame_cutoff_seconds']))
    if at >= deadline:
        raise Skip('paper_cutoff_elapsed')

    read = current_offers(db, ids=[decision['offer_id']], games=[(source_id, source_start)],
                          paper=True, observed=True, exact=True, at=at)
    if len(read) != 1:
        raise Skip('paper_source_offer_unavailable')
    repriced = risk if _reprices(item) else None
    quote_deadline = _production_confirmed(read[0], decision, at, evidence, risk=repriced,
                                           sequence_floor=sequence_floor)
    current_at = _clock()
    if current_at >= deadline:
        raise Skip('paper_cutoff_elapsed')
    if current_at >= quote_deadline:
        raise Skip('paper_evidence_expired')
    return config, min(deadline, quote_deadline)


def _save_recheck(db, item, evidence):
    db.execute('''UPDATE public.novig_paper_work SET paper_evidence=paper_evidence
        || jsonb_build_object('send_recheck',%s::jsonb) WHERE campaign_id=%s AND ticket_id=%s''',
        (Jsonb(evidence), item['campaign_id'], item['ticket_id']))


def _exposure(db, order, *, at=None):
    # Reserve worst cash for unsettled orders. Treat sent cash as at risk for
    # the daily cap until the next Eastern day even when a position is graded.
    return db.execute('''SELECT COALESCE(sum(cash) FILTER (WHERE unsettled),0) open_cash,
             COALESCE(sum(cash) FILTER (WHERE sent_today),0) daily_cash
        FROM (SELECT CASE WHEN i.state='filled' THEN i.actual_cost+i.actual_fee ELSE i.maximum_cash END cash,
           (i.state<>'filled' OR NOT COALESCE(i.evidence_reference->>'reference'=w.ticket_id
                    AND grade.payload->'tickets'->w.ticket_id->>'state' = ANY(%s),false)) unsettled,
             (i.dispatched_at AT TIME ZONE 'America/New_York')::date
                 =(COALESCE(%s::timestamptz,statement_timestamp()) AT TIME ZONE 'America/New_York')::date sent_today
           FROM public.execution_order_intent i
           LEFT JOIN public.novig_paper_work w ON w.intent_id=i.id
           LEFT JOIN public.paper_price_audit_decision d ON (d.campaign_id,d.ticket_id)=(w.campaign_id,w.ticket_id)
           LEFT JOIN public.ev_experiment_game g ON g.id=d.game_id
           ''' + result_scope.CURRENT_GRADE_JOIN + '''
           WHERE i.environment='novig_paper' AND i.connection_id=%s AND i.id IS DISTINCT FROM %s AND i.dispatched_at IS NOT NULL
             AND i.state IN ('filled','open','partially_filled','queued','needs_reconciliation')) scoped''',
        (sorted(RESOLVED), at, order['connection_id'], order['id'])).fetchone()


def reserved_cash(db):
    """All dispatched simulated orders, including fills with no work link."""
    at = db.execute('SELECT transaction_timestamp() AS at').fetchone()['at']
    rows = db.execute("""SELECT DISTINCT connection_id FROM public.execution_order_intent
        WHERE environment='novig_paper' AND dispatched_at IS NOT NULL ORDER BY connection_id""")
    positions = [_exposure(db, dict(connection_id=row['connection_id'], id=None), at=at) for row in rows]
    return dict(as_of=at.isoformat(), connections=len(positions),
                **{key: format(sum((row[key] for row in positions), Decimal(0)), 'f')
                   for key in ('open_cash', 'daily_cash')})


def _exceeds_budget(risk, exposure, maximum_cash):
    return any(risk[key] is not None and exposure[field] + maximum_cash > Decimal(risk[key])
               for key, field in (('open_exposure_budget', 'open_cash'), ('daily_loss_limit', 'daily_cash')))


def _validate(db, item, order, stop, send_by, *, paper_proof=None):
    from app.collection.runtime_status import AUTHORITY_LOCK
    from app.research import records
    from app.storage.pregame_clock import CLOCK_LOCK
    from .paper_board import QuoteAuthorityBusy, _lock_novig_inputs

    if stop.is_set():
        return 'paper_worker_stopping', send_by
    for lock in (records.CURRENT_LOCK, records.LOCK, AUTHORITY_LOCK):
        if not db.execute('SELECT pg_try_advisory_xact_lock_shared(%s) AS held', (lock,)).fetchone()['held']:
            return 'paper_current_authority_busy', send_by
    decision = item['payload']
    reprices = _reprices(item)
    try:
        # Web keeps its existing source-writer fence and read-only grants.
        # Exact market writers also fence independent quote publication.
        if not _lock_novig_inputs(db, decision['source_event_id'], decision['source_book'],
                                  None if reprices else decision['reference'],
                                  row_locks=False):
            return 'paper_source_reference_unavailable', send_by
    except QuoteAuthorityBusy:
        return 'paper_current_authority_busy', send_by
    if not db.execute('SELECT pg_try_advisory_xact_lock_shared(%s,hashtext(%s)) AS held',
                      (CLOCK_LOCK, item['payload']['source_event_id'])).fetchone()['held']:
        return 'paper_schedule_authority_busy', send_by
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', ('execution-config:' + item['campaign_id'],))
    evidence = {}
    try:
        config, deadline = _authority(db, item, evidence=evidence,
                                      sequence_floor=(paper_proof or {}).get('production_sequence'))
        send_by = min(deadline, send_by)
        if config['id'] != order['configuration_id']:
            raise Skip('paper_execution_settings_changed')
        if _clock() >= send_by:
            raise Skip('paper_evidence_expired')
        if reprices:
            latest = evidence['production_confirmed']
            if not _lock_novig_inputs(db, decision['source_event_id'], decision['source_book'],
                                      latest['reference'], row_locks=False):
                raise Skip('paper_source_reference_unavailable')
            if (str(order['market_id']) != paper_proof['market_id'] or str(order['outcome_id']) != paper_proof['outcome_id']
                    or order['evidence_reference']['fee_terms'] != paper_proof['fee_terms']):
                raise Skip('paper_order_terms_changed_on_recovery')
            levels = {F(level['price']): level['quantity'] for level in paper_proof['levels']}
            full_size(levels, paper_proof['fee_terms'], decision, config['risk'], evidence=evidence,
                      current=latest, order=order)
            evidence.update(checked_at=_clock().isoformat(), paper_sequence=paper_proof['sequence'])
            if latest['verified_book_sequence'] is not None:
                paper_proof['production_sequence'] = latest['verified_book_sequence']
            _save_recheck(db, item, evidence)
    except QuoteAuthorityBusy:
        return 'paper_current_authority_busy', send_by
    except Skip as error:
        reason = str(error)
        evidence.update(reason=reason, checked_at=_clock().isoformat())
        _save_recheck(db, item, evidence)
        return reason, send_by
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError) as error:
        failure(__name__, 'paper_send_evidence', error)
        evidence.update(reason='paper_evidence_unverified', checked_at=_clock().isoformat())
        _save_recheck(db, item, evidence)
        return 'paper_evidence_unverified', send_by

    risk = config['risk']
    if risk['open_exposure_budget'] is None and risk['daily_loss_limit'] is None:
        return None, send_by
    if _exceeds_budget(risk, _exposure(db, order), order['maximum_cash']):
        return 'paper_exposure_limit', send_by
    return None, send_by


def _save_skip(db, item, reason, evidence):
    _save_preflight(db, item, evidence, reason=reason)


def _save_preflight(db, item, evidence, *, reason=None, intent_id=None, terminal=True):
    ended_at = _clock()
    evidence.update(observed_at=ended_at.isoformat(), reason=reason,
                    decision_to_preflight_seconds=(ended_at - item['decided_at']).total_seconds())
    if evidence.get('started_at'):
        evidence['preflight_seconds'] = (ended_at - stamp(evidence['started_at'])).total_seconds()
    db.execute('''UPDATE public.novig_paper_work SET skip_reason=%s, intent_id=COALESCE(%s,intent_id),
        paper_evidence=%s::jsonb || jsonb_build_object(
            'preflights',COALESCE(paper_evidence->'preflights',
                CASE WHEN paper_evidence IS NULL OR paper_evidence ? 'candidate_search'
                     THEN '[]'::jsonb ELSE jsonb_build_array(paper_evidence) END)
                ||jsonb_build_array(%s::jsonb))
            || CASE WHEN paper_evidence ? 'candidate_search'
               THEN jsonb_build_object('candidate_search',paper_evidence->'candidate_search') ELSE '{}'::jsonb END
        WHERE campaign_id=%s AND ticket_id=%s''',
        (reason if terminal else None, intent_id, Jsonb(evidence), Jsonb(evidence),
         item['campaign_id'], item['ticket_id']))


def _known_no_send(db, order):
    if not order or order['state'] != 'rejected' or order['venue_order_id']:
        return None
    key = 'venue_submission_response' if order['dispatched_at'] else 'local_rejection'
    event = db.execute('''SELECT evidence FROM public.execution_order_event
        WHERE intent_id=%s AND event_key=%s''', (order['id'], key)).fetchone()
    known = (event or {}).get('evidence', {})
    if not order['dispatched_at'] or known.get('unsent') is True:
        return known.get('code') or 'paper_no_send'
    return None


def _execute(db, connector, adapter, item, stop):
    decision = item['payload']
    reprices = _reprices(item)
    campaign_id = item['campaign_id']
    candidate_id = item.get('candidate_ticket_id', item['ticket_id'])
    intent_id = uuid5(NAMESPACE_URL, f'predict:novig-paper:{campaign_id}:{candidate_id}')
    started = _clock()
    evidence = dict(environment=PAPER_ENVIRONMENT, started_at=started.isoformat(),
                    dashboard_ev=decision.get('modeled_net_ev'), dashboard_revision=decision.get('offer_revision'))
    if reprices:
        evidence['candidate'] = item['candidate']

    def record_skip(reason, *, order=None):
        if order:
            evidence['intent_id'] = str(order['id'])
            row = db.execute('''SELECT paper_evidence->'send_recheck' recheck FROM public.novig_paper_work
                WHERE campaign_id=%s AND ticket_id=%s''', (campaign_id, item['ticket_id'])).fetchone()
            if row and row['recheck']:
                evidence['send_recheck'] = row['recheck']
        _save_preflight(db, item, evidence, reason=reason, terminal=not reprices)
        return reason

    try:
        if reprices:
            prior = execution._order(db, intent_id)
            if reason := _known_no_send(db, prior):
                saved = item.get('paper_evidence') or {}
                if (saved.get('candidate') or {}).get('ticket_id') == candidate_id:
                    evidence.update({key: value for key, value in saved.items()
                                     if key not in ('preflights', 'candidate_search')})
                return record_skip(reason, order=prior)
        config, deadline = _authority(db, item, evidence=evidence)
        levels, paper_valid_until = resolve_paper(adapter, decision, item['source_evidence'], evidence)
        current = evidence['production_confirmed'] if reprices else None
        plan = full_size(levels, evidence['fee_terms'], decision, config['risk'], evidence=evidence, current=current)
        evidence['size'] = dict(plan, limit=str(plan['limit']))
        send_by = min(deadline, paper_valid_until)
        evidence['send_by'] = send_by.isoformat()
        if _clock() >= send_by:
            raise Skip('paper_evidence_expired')
        with db.transaction():
            order = execution._order(db, intent_id)
            if order:
                if (order['market_id'] != UUID(evidence['market_id'])
                        or order['outcome_id'] != UUID(evidence['outcome_id'])
                        or order['connection_id'] != adapter.connection_id
                        or order['limit_price'] != plan['limit'] or order['native_quantity'] != plan['quantity']
                        or order['evidence_reference']['fee_terms'] != evidence['fee_terms']):
                    raise Skip('paper_order_terms_changed_on_recovery')
            else:
                order = execution.create_intent(
                    db, intent_id=intent_id, configuration_id=config['id'], environment=PAPER_ENVIRONMENT,
                    market_id=evidence['market_id'], outcome_id=evidence['outcome_id'],
                    connection_id=adapter.connection_id, limit_price=plan['limit'], native_quantity=plan['quantity'],
                    expires_at=deadline, fee_terms=evidence['fee_terms'], phase='OPEN_PREGAME',
                    evidence_reference=candidate_id, time_in_force='FOK')
            if reprices:
                evidence['intent_id'] = str(intent_id)
            _save_preflight(db, item, evidence, intent_id=intent_id)
    except (Skip, execution.ExecutionStopped) as error:
        return record_skip('paper_stopped' if isinstance(error, execution.ExecutionStopped) else str(error))
    except httpx.HTTPError:
        return record_skip('paper_catalog_or_book_unavailable')
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError) as error:
        failure(__name__, 'paper_preflight', error)
        reason = 'paper_publication_stale' if str(error) == 'paper_publication_stale' else 'paper_evidence_unverified'
        return record_skip(reason)

    proof = dict(evidence, production_sequence=current['verified_book_sequence']) if reprices else None
    def validate(connection, saved, latest_cutoff):
        return _validate(connection, item, saved, stop, latest_cutoff, paper_proof=proof)

    order = execution.dispatch(connector, intent_id, adapter, validate=validate, send_by=send_by)
    if reprices and (reason := _known_no_send(db, order)):
        return record_skip(reason, order=order)
    if order['dispatched_at'] and order['state'] not in execution.FINAL:
        _reconcile(connector, intent_id, adapter)
    return None


def _reconcile(connector, intent_id, adapter):
    try:
        execution.reconcile(connector, intent_id, adapter)
    except (httpx.HTTPError, ArithmeticError, AttributeError, KeyError, TypeError, ValueError) as error:
        failure(__name__, 'paper_signed_reconciliation', error)
        with connector() as db, db.transaction():
            current = execution._order(db, intent_id, lock=True)
            if current['state'] not in execution.FINAL:
                execution._record(db, intent_id, 'paper_reconciliation_unverified', 'needs_reconciliation',
                                  {'code': 'paper_reconciliation_unverified'})
                db.execute("""UPDATE public.execution_order_intent SET state='needs_reconciliation' WHERE id=%s""",
                           (intent_id,))


_OCCURRENCE_STOPS = frozenset({
    'stopped', 'paper_stopped', 'paper_worker_stopping', 'paper_outside_activation', 'paper_campaign_expired',
    'paper_campaign_retired',
    'paper_occurrence_rescheduled', 'paper_outside_decision_window', 'paper_collection_stopped',
    'paper_cutoff_elapsed', 'paper_execution_settings_changed', 'paper_execution_settings_unavailable',
    'paper_reconciliation_hold', 'paper_candidate_policy_unavailable',
})


def _selection(decision):
    market = decision['market']
    side = market['side']
    label = decision.get(side) or side.title()
    if (line := market['line']) is not None:
        exact = F(line)
        if exact.denominator in (1, 2):
            line = str(Decimal(exact.numerator) / Decimal(exact.denominator))
        if market['family'] == 'spread' and exact > 0:
            line = '+' + line
        label += ' ' + line
    return label


def _candidates(item):
    primary = item['payload']
    manifest = primary['candidate_set']
    if manifest['policy'] != CANDIDATE_POLICY:
        raise Skip('paper_candidate_policy_unavailable')
    saved = [dict(ordinal=manifest['primary_ordinal'], ticket_id=item['ticket_id'], decision=primary,
                  source_evidence=item['source_evidence']), *manifest['alternates']]
    ordinals = [candidate['ordinal'] for candidate in saved]
    identities = [candidate['ticket_id'] for candidate in saved]
    if (not all(type(rank) is int and rank > 0 for rank in ordinals) or len(set(ordinals)) != len(saved)
            or len(set(identities)) != len(saved)):
        raise Skip('paper_candidate_manifest_unverified')
    result = []
    for candidate in sorted(saved, key=lambda candidate: candidate['ordinal']):
        decision = candidate['decision']
        if (any(decision[key] != primary[key] for key in ('variant', 'source_event_id', 'source_start_at',
                                                        'kickoff_at', 'league'))
                or decision['market']['event_id'] != primary['market']['event_id']):
            raise Skip('paper_candidate_manifest_unverified')
        meta = dict(rank=candidate['ordinal'], ticket_id=candidate['ticket_id'], offer_id=decision['offer_id'],
                    revision=decision['offer_revision'], selection=_selection(decision),
                    production_ev=decision['modeled_net_ev'])
        result.append(dict(item, payload=decision, candidate_ticket_id=candidate['ticket_id'],
                           source_evidence=candidate['source_evidence'], candidate=meta))
    return result, manifest.get('production_attempts', ())


def _save_search(db, item, search, *, reason=None):
    db.execute('''UPDATE public.novig_paper_work SET skip_reason=%s,
        paper_evidence=COALESCE(paper_evidence,'{}'::jsonb) || jsonb_build_object('candidate_search',%s::jsonb)
        WHERE campaign_id=%s AND ticket_id=%s''', (reason, Jsonb(search), item['campaign_id'], item['ticket_id']))


def _search_candidates(db, connector, adapter, item, stop):
    try:
        candidates, board = _candidates(item)
    except (KeyError, TypeError, ValueError, ArithmeticError) as error:
        failure(__name__, 'paper_candidate_manifest', error)
        _save_skip(db, item, 'paper_candidate_manifest_unverified', {})
        return
    search = dict(candidates=[candidate['candidate'] for candidate in candidates], production_attempts=board,
                  terminal_reason=None)
    _save_search(db, item, search)
    if adapter is None:
        reason = 'paper_connection_unavailable'
    else:
        reason = None
        completed = {(step.get('candidate') or {}).get('ticket_id'): step['reason']
                     for step in (item.get('paper_evidence') or {}).get('preflights', ()) if step.get('reason')}
        for candidate in candidates:
            if stop.is_set():
                return
            candidate_id = candidate['candidate_ticket_id']
            reason = completed.get(candidate_id) or _execute(db, connector, adapter, candidate, stop)
            if not reason:
                _save_search(db, item, dict(search, selected_ticket_id=candidate_id))
                return
            if reason in _OCCURRENCE_STOPS:
                break
    terminal = reason if reason in _OCCURRENCE_STOPS or adapter is None else 'paper_candidates_exhausted'
    _save_search(db, item, dict(search, terminal_reason=terminal), reason=terminal)


def tick(connector=connect, *, adapter_factory=NovigPaper, stop=None):
    from app.collection.current_policy import novig_only
    if novig_only():
        return False
    """Poll durable work under a session lock. Prefetch before claiming dispatch."""
    stop = stop or Event()
    with connector() as db:
        db.execute("SET statement_timeout='4s'")
        if not db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS held",
                          ('novig-paper-automation',)).fetchone()['held']:
            return
        pending = db.execute('''SELECT w.*,a.payload,a.target_at,a.schedule_id,a.decided_at,d.quote_expires_at,
                   c.payload->>'candidate_policy' candidate_policy,i.dispatched_at,i.connection_id,
                   COALESCE(event.evidence->'unsent'='true'::jsonb,false) confirmed_unsent
            FROM public.novig_paper_work w
            JOIN public.paper_price_audit_decision a USING (campaign_id,ticket_id,game_id)
            JOIN public.paper_first_decision d USING (campaign_id,game_id,schedule_id,target_at)
            JOIN public.paper_campaign c ON c.id=w.campaign_id
            LEFT JOIN public.execution_order_intent i ON i.id=w.intent_id
            LEFT JOIN public.execution_order_event event ON event.intent_id=i.id
                AND event.event_key='venue_submission_response'
            WHERE w.skip_reason IS NULL AND (
                (i.dispatched_at IS NOT NULL AND i.state NOT IN ('filled','rejected','canceled'))
                OR (w.campaign_id=(SELECT id FROM public.paper_campaign
                    WHERE payload->>'experiment_policy'=%s AND payload->>'variant'=%s
                    ORDER BY created_at DESC,id LIMIT 1)
                    AND (i.state IS NULL OR i.state='queued' AND i.dispatched_at IS NULL
                    OR (i.state='rejected' AND c.payload->>'candidate_policy'=%s
                        AND (i.dispatched_at IS NULL OR event.evidence->'unsent'='true'::jsonb)))))
            ORDER BY (i.dispatched_at IS NULL), a.decided_at, w.ticket_id LIMIT 32''',
            (POLICY, VARIANT, CANDIDATE_POLICY)).fetchall()
        if not pending or stop.is_set():
            return
        try:
            adapter = adapter_factory()
        except (OSError, ValueError) as error:
            failure(__name__, 'paper_connection_unavailable', error)
            adapter = None
        for item in pending:
            if stop.is_set():
                break
            if item['dispatched_at'] and not item.get('confirmed_unsent'):
                if adapter is not None and item['connection_id'] == adapter.connection_id:
                    _reconcile(connector, item['intent_id'], adapter)
                continue
            # Signed reconciliation uses the claimed intent. Only an unsent
            # item needs its complete frozen audit to authorize a new order.
            try:
                item = hydrate(db, item)
            except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError) as error:
                failure(__name__, 'paper_decision_audit_evidence', error)
                _save_skip(db, item, 'paper_evidence_unverified', {'decision_audit_status': 'unavailable'})
                continue
            if _reprices(item):
                _search_candidates(db, connector, adapter, item, stop)
            elif adapter is None:
                _save_skip(db, item, 'paper_connection_unavailable', {})
            else:
                _execute(db, connector, adapter, item, stop)


def _wire(value):
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    return value


def _attempt_summary(source, status, reason, intent_id, dispatched):
    search = source.get('candidate_search') or {}
    if not search:
        return {}
    checked = {(step.get('candidate') or {}).get('ticket_id'): step
               for step in source.get('preflights', ())}
    terminal = search['terminal_reason'] or (reason if status == 'skipped' else None)
    selected_id = search.get('selected_ticket_id')
    if selected_id is None and dispatched and status != 'skipped':
        selected_id = (source.get('candidate') or {}).get('ticket_id')
    attempts = [dict(rank=row['ordinal'], ticket_id=row['ticket_id'], offer_id=row.get('offer_id'),
                     revision=row['offer_revision'], decision_revision=row['offer_revision'],
                     selection=row.get('selection'), production_ev=row.get('modeled_ev'), paper_ev=None,
                     reason=row['reason'], status='production_skipped', intent_id=None)
                for row in search.get('production_attempts', ()) if row.get('reason')]
    selected = None
    for candidate in search['candidates']:
        step = checked.get(candidate['ticket_id'])
        view = dict(candidate, decision_revision=candidate['revision'], paper_ev=None, intent_id=None,
                    reason=terminal, status='not_reached' if terminal or selected_id else 'pending')
        if step is not None:
            recheck = step.get('send_recheck') or {}
            if candidate['ticket_id'] == (source.get('candidate') or {}).get('ticket_id'):
                recheck = source.get('send_recheck') or recheck
            production = recheck.get('production_confirmed') or step.get('production_confirmed') or {}
            sizing = recheck.get('sizing') or step.get('sizing') or {}
            view.update(revision=production.get('revision') or view['revision'],
                        production_ev=production.get('modeled_net_ev') or view['production_ev'],
                        paper_ev=sizing.get('paper_ev'), intent_id=step.get('intent_id'),
                        reason=step['reason'], status='skipped' if step['reason'] else 'qualified')
        if terminal and step and not step['reason'] and step.get('intent_id') == intent_id:
            view.update(status='skipped', reason=terminal)
        if candidate['ticket_id'] == selected_id:
            view.update(status=status, reason=reason, intent_id=intent_id)
            selected = view
        attempts.append(view)
    return dict(attempts=sorted(attempts, key=lambda attempt: attempt['rank']), selected_candidate=selected,
                candidate_terminal_reason=terminal)


def results(db, campaign_id, tickets, *, audit=False):
    """Project committed execution evidence for a page of modeled tickets."""
    if not tickets:
        return {}
    rows = db.execute('''SELECT w.ticket_id,w.intent_id,w.skip_reason,w.paper_evidence,
            (c.payload->>'expires_at')::timestamptz campaign_expiry,r.cutoff_at,
            i.market_id,i.outcome_id,i.limit_price,i.native_quantity,i.maximum_cash,i.time_in_force,
            i.dispatched_at,i.venue_order_id,i.filled_quantity,i.actual_cost,i.actual_fee,i.state,
            latest.evidence latest
        FROM public.novig_paper_work w
        JOIN public.paper_campaign c ON c.id=w.campaign_id
        LEFT JOIN public.paper_campaign_retirement r ON r.campaign_id=w.campaign_id
        LEFT JOIN public.execution_order_intent i ON i.id=w.intent_id
        LEFT JOIN LATERAL (SELECT evidence FROM public.execution_order_event e WHERE e.intent_id=i.id
            AND e.kind IN ('rejected','order_snapshot','needs_reconciliation')
            ORDER BY e.recorded_at DESC,e.event_key DESC LIMIT 1) latest ON true
        WHERE w.campaign_id=%s AND w.ticket_id=ANY(%s)''', (campaign_id, tickets)).fetchall()
    found = {}
    at = _clock()
    for row in rows:
        expiry, cutoff = row.pop('campaign_expiry'), row.pop('cutoff_at')
        # A durable claim can precede a lost acknowledgement. Reconcile it
        # on the original run even when the campaign has since ended.
        if not row['skip_reason'] and not row['dispatched_at'] and row['state'] in (None, 'queued'):
            row['skip_reason'] = novig_end_reason(expiry, cutoff, at)
        reason = row['skip_reason']
        latest = row.pop('latest') or {}
        source = row.pop('paper_evidence')
        if not reason:
            reason = latest.get('code') or latest.get('reason')
        if row['skip_reason'] or (row['state'] == 'rejected' and (not row['dispatched_at'] or latest.get('unsent'))):
            status = 'skipped'
        elif row['state'] == 'filled':
            status = 'filled'
        elif row['state'] in ('canceled', 'rejected'):
            status = 'rejected_unfilled'
            reason = reason or ('paper_fok_rejected' if row['state'] == 'rejected' else 'paper_fok_canceled')
        elif row['state'] == 'needs_reconciliation':
            status = 'awaiting_reconciliation'
            reason = reason or 'paper_signed_confirmation_pending'
        elif row['dispatched_at']:
            status = 'submitted'
        else:
            status = 'pending'
        view = {key: _wire(value) for key, value in row.items() if key not in ('skip_reason', 'state')}
        view.update(status=status, reason=reason, venue_status=latest.get('status'))
        view.update(_attempt_summary(source or {}, status, reason, view['intent_id'], row['dispatched_at']))
        if sizing := (source or {}).get('sizing'):
            checked = sizing['limits_checked']
            limit = checked[-1] if checked else {}
            view['preflight'] = dict(dashboard_ev=sizing['dashboard_ev'], paper_ev=sizing['paper_ev'],
                                     limit=limit.get('limit'), quantity=limit.get('quantity'),
                                     depth=limit.get('depth'), fee_bound=limit.get('fee_bound'))
        if row['filled_quantity']:
            payout = row['filled_quantity'] * execution.NATIVE_PAYOUT
            spent = row['actual_cost'] + row['actual_fee']
            view.update(average_price=str(row['actual_cost'] / payout), spent=str(spent), net_win_usd=str(payout-spent))
        if audit:
            events = db.execute('''SELECT event_key,kind,recorded_at,venue_order_id,venue_fill_id,evidence
                FROM public.execution_order_event WHERE intent_id=%s ORDER BY recorded_at,event_key''',
                (row['intent_id'],)).fetchall() if row['intent_id'] else []
            view.update(paper_evidence=source, events=[{k: _wire(v) for k, v in event.items()} for event in events])
            if 'attempts' in view:
                previous_ids = sorted({UUID(attempt['intent_id']) for attempt in view['attempts']
                                       if attempt['intent_id'] and attempt['intent_id'] != view['intent_id']})
                attempt_events = {str(identity): [] for identity in previous_ids}
                if previous_ids:
                    previous_events = db.execute('''SELECT event.intent_id,event.event_key,event.kind,event.recorded_at,
                            event.venue_order_id,event.venue_fill_id,event.evidence
                        FROM public.execution_order_event event
                        JOIN public.execution_order_intent intent ON intent.id=event.intent_id
                        JOIN public.execution_configuration config ON config.id=intent.configuration_id
                        WHERE config.campaign_id=%s AND event.intent_id=ANY(%s)
                        ORDER BY event.intent_id,event.recorded_at,event.event_key''',
                        (campaign_id, previous_ids)).fetchall()
                    for event in previous_events:
                        attempt_events[str(event.pop('intent_id'))].append({k: _wire(v) for k, v in event.items()})
                view['attempt_events'] = attempt_events
        found[row['ticket_id']] = view
    return found


def read_result(db, campaign_id, ticket_id):
    from .workspace import UnknownSelection

    value = results(db, campaign_id, [ticket_id], audit=True).get(ticket_id)
    if not value:
        raise UnknownSelection('No Novig Paper attempt for this ticket.')
    return value


def main():
    from app.collection.current_policy import load_operating_mode, novig_only
    load_operating_mode()
    if novig_only():
        return
    import signal

    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    while not stop.is_set():
        try:
            tick(stop=stop)
        except Exception as error:
            failure(__name__, 'paper_execution_worker', error)
        stop.wait(POLL_SECONDS)


if __name__ == '__main__':
    main()
