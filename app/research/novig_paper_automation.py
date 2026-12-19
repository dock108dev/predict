"""Execute newly committed Win $25 decisions against the signed Paper venue."""

from datetime import timedelta
from decimal import Decimal
from fractions import Fraction as F
from threading import Event
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
from psycopg.types.json import Jsonb

from app.collection.native_trading_novig import roles
from app.collection.novig_experiment_depth import (
    BOOK_FRESH_SECONDS, BOOK_LEVELS, CATALOG_FRESH_SECONDS, EVENT_FRESH_SECONDS,
    MARKET_TYPES, _outcomes, _price_quantity,
)
from app.comparison.sgo_native_binding import settlement_profile
from app.diagnostics import failure
from app.normalization.names import name_key
from app.storage.native_trading_dashboard import current_offers
from app.storage.store import connect, hashed, now, stamp

from . import execution_framework as execution
from .novig_paper_execution import NovigPaper, PAPER_ENVIRONMENT
from .paper_price_audit import REFERENCE_KEYS, _quote_identity

CAMPAIGN = '2a43aff6ce9bd211f49e94174809a0860a7dacd081c9dbb3f506b8df4617c218'
POLICY = 'novig-final-ten-minutes-1'
VARIANT = 'win_25'
POLL_SECONDS = 1


class Skip(ValueError):
    """The exact ticket cannot be submitted on Paper."""


def _clock():
    return stamp(now())


def activation_lock(db, *, shared=False):
    kind = '_shared' if shared else ''
    db.execute(f'SELECT pg_advisory_xact_lock{kind}(hashtextextended(%s, 0))',
               ('execution-paper-stop:' + CAMPAIGN,))


def _campaign(db):
    return db.execute('''SELECT c.payload, r.cutoff_at, a.activated_at, a.stopped_at
        FROM public.paper_campaign c LEFT JOIN public.paper_campaign_retirement r ON r.campaign_id=c.id
        LEFT JOIN public.novig_paper_activation a ON a.campaign_id=c.id
        WHERE c.id=%s''', (CAMPAIGN,)).fetchone()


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
    return dict(campaign_id=CAMPAIGN, state=state, cutoff_at=_cutoff(row).isoformat(),
                activated_at=row['activated_at'].isoformat() if row['activated_at'] else None,
                stopped_at=row['stopped_at'].isoformat() if row['stopped_at'] else None)


def change_control(db, action):
    with db.transaction():
        activation_lock(db)
        row = _campaign(db)
        config = execution._latest_configuration(db, CAMPAIGN)
        if not row or not config:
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
                VALUES (%s,%s) ON CONFLICT DO NOTHING''', (CAMPAIGN, at))
        elif action == 'stop':
            execution.stop(db, config['id'], PAPER_ENVIRONMENT)
            db.execute('''INSERT INTO public.novig_paper_activation(campaign_id,activated_at,stopped_at)
                VALUES (%s,NULL,%s) ON CONFLICT (campaign_id) DO UPDATE
                SET stopped_at=COALESCE(novig_paper_activation.stopped_at,EXCLUDED.stopped_at)''',
                (CAMPAIGN, at))
        else:
            raise ValueError('Choose Activate or Stop for Novig Paper.')
        return control(db)


def enqueue(db, row, ticket, offer, *, decided_at):
    """Write the handoff in the immutable decision's transaction."""
    event = offer['record']['event']
    sr = event.get('shared_provider_ids', {}).get('sportradar_match_urn')
    labels = {identity: name for name, identity in event.get('participants', {}).items()}
    evidence = dict(sportradar_id=sr, roles={side: event[side] for side in ('home', 'away')},
                    labels={side: labels.get(event[side]) for side in ('home', 'away')},
                    subjects=event.get('native_role_evidence', {}).get('subjects'),
                    market_rules=offer['record']['market_identity']['rules'],
                    reference_valid_until=(stamp(offer['reference_valid_until']).isoformat()
                                           if offer.get('reference_valid_until') else None))
    db.execute('''INSERT INTO public.novig_paper_work(campaign_id,ticket_id,game_id,match_key,source_evidence)
        SELECT campaign_id,%s,%s,%s,%s FROM public.novig_paper_activation
        WHERE campaign_id=%s AND activated_at<%s AND stopped_at IS NULL
        ON CONFLICT DO NOTHING''', (ticket['id'], row['game_id'],
                                  f"{row['league']}:{sr or event['id']}", Jsonb(evidence),
                                  CAMPAIGN, decided_at))


def _participant_basis(source, canonical, labels, subjects):
    source_roles = source['roles']
    if canonical == source_roles:
        return 'same_role_id'
    for side in ('home', 'away'):
        left, right = source_roles[side], canonical[side]
        if left != right and not (left.startswith('novig:team:') or right.startswith('novig:team:')):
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
    if not basis:
        raise Skip('paper_participant_roles_conflict')
    evidence.update(participant_basis=basis, participant_labels=labels)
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
    evidence.update(book_receipt=book_receipt, sequence=orderbook['seq'],
                    levels=[{'price': str(p), 'quantity': qty} for p, qty in sorted(levels.items())])
    return levels, min(stamp(r['valid_until']) for r in (event_receipt, market_receipt, book_receipt))


def full_size(levels, terms, decision, risk):
    """Use a conservative worst-price debit including one fee rounding per unit."""
    target = F(decision['target_profit_usd'])
    odds_min, odds_max = F(1, 4), F(3, 4)
    minimum = max(F(decision['minimum_ev']), F(risk['minimum_ev'] or 0))
    probability = F(decision['reference']['fair_probability'])
    original_limit = F(decision['book']['ask_price'])
    ceiling = min(F(value) for value in (decision['cash_commitment_usd'], risk['per_order_budget'],
                  risk['per_game_budget']) if value is not None)
    if not isinstance(terms, dict) or 'preGame' not in terms:
        raise Skip('paper_fee_terms_unverified')
    depth, reason = 0, 'paper_insufficient_depth'
    for price in sorted(levels):
        depth += levels[price]
        if not odds_min <= price <= odds_max:
            raise Skip('paper_odds_outside_range')
        if risk['price_movement_limit'] is not None and abs(price - original_limit) > F(risk['price_movement_limit']):
            reason = 'paper_price_movement_limit'
            continue
        limit = execution._limit_price(Decimal(price.numerator) / Decimal(price.denominator))
        try:
            fee = F(execution.modeled_fee(terms, 'OPEN_PREGAME', execution.max_fee_price(limit), 1))
        except (KeyError, TypeError, ValueError) as error:
            raise Skip('paper_fee_terms_unverified') from error
        unit = price / 100 + fee
        win = F(1, 100) - unit
        ev = probability / (100 * unit) - 1
        if ev <= minimum:
            raise Skip('paper_ev_at_or_below_minimum')
        if win <= 0:
            raise Skip('paper_net_win_unavailable')
        quantity = -(-target // win)
        if quantity * unit > ceiling:
            raise Skip('paper_cost_ceiling')
        if depth >= quantity:
            return dict(limit=limit, quantity=quantity, depth=depth, maximum_cash=str(quantity * unit),
                        minimum_net_win=str(quantity * win), ev=str(ev), fee_bound=str(quantity * fee))
    raise Skip(reason)


def _authority(db, item):
    """Read the current occurrence and the exact frozen reference basis."""
    at = _clock()
    decision = item['payload']
    campaign = _campaign(db)
    if not campaign or campaign['stopped_at']:
        raise Skip('paper_stopped')
    if not campaign['activated_at'] or item['decided_at'] <= campaign['activated_at']:
        raise Skip('paper_outside_activation')
    if at >= _cutoff(campaign):
        raise Skip('paper_campaign_expired')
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
    config = execution._latest_configuration(db, CAMPAIGN)
    risk = config['risk']
    if decision['market']['family'] not in risk['eligible_markets']:
        raise Skip('paper_market_outside_risk_settings')
    reference_deadline = item['source_evidence']['reference_valid_until']
    if not reference_deadline or at >= stamp(reference_deadline):
        raise Skip('paper_reference_stale')
    deadline = min(_cutoff(campaign), item['quote_expires_at'], stamp(reference_deadline),
                   kickoff - timedelta(seconds=risk['pregame_cutoff_seconds']))
    if at >= deadline:
        raise Skip('paper_cutoff_elapsed')

    read = current_offers(db, ids=[decision['offer_id']], games=[(source_id, source_start)],
                          paper=True, observed=True, exact=True, at=at)
    if len(read) != 1:
        raise Skip('paper_source_offer_unavailable')
    offer = read[0]
    state = offer['state']
    if (state['game_closed'] or state['outside_window'] or state['schedule_changed'] or not state['active']
            or not offer['book'] or _quote_identity(offer['book']) != decision['market']):
        raise Skip('paper_source_market_changed')
    old = decision['reference']
    current = offer['reference']
    if (not current or not offer['reference_valid_until'] or at >= offer['reference_valid_until']
            or any(current.get(key) != old[key] for key in ('book', 'event_id', 'market', 'selection_policy'))
            or F(current['probability']) != F(old['fair_probability'])
            or current['selected_outcome'] != old['selected_side']
            or {tuple(price.get(k) for k in REFERENCE_KEYS) for price in current['prices']}
               != {tuple(price.get(k) for k in REFERENCE_KEYS) for price in old['prices']}):
        raise Skip('paper_reference_changed')
    deadline = min(deadline, offer['reference_valid_until'], state['ranked_until'])
    if _clock() >= deadline:
        raise Skip('paper_cutoff_elapsed')
    return config, deadline


def _validate(db, item, order, stop, send_by):
    from app.research import records
    from app.storage.native_trading import PUBLICATION_LOCK
    from app.storage.pregame_clock import CLOCK_LOCK

    if stop.is_set():
        return 'paper_worker_stopping', send_by
    for lock in (PUBLICATION_LOCK, records.CURRENT_LOCK, records.LOCK):
        if not db.execute('SELECT pg_try_advisory_xact_lock_shared(%s) AS held', (lock,)).fetchone()['held']:
            return 'paper_current_authority_busy', send_by
    if not db.execute('SELECT pg_try_advisory_xact_lock_shared(%s,hashtext(%s)) AS held',
                      (CLOCK_LOCK, item['payload']['source_event_id'])).fetchone()['held']:
        return 'paper_schedule_authority_busy', send_by
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', ('execution-config:' + CAMPAIGN,))
    try:
        config, deadline = _authority(db, item)
    except Skip as error:
        return str(error), send_by
    send_by = min(deadline, send_by)
    if config['id'] != order['configuration_id']:
        return 'paper_execution_settings_changed', send_by
    if _clock() >= send_by:
        return 'paper_evidence_expired', send_by

    risk = config['risk']
    if risk['open_exposure_budget'] is None and risk['daily_loss_limit'] is None:
        return None, send_by
    # Reserve worst cash for unsettled orders. Treat sent cash as at risk for
    # the daily cap until the next Eastern day even when a position is graded.
    exposure = db.execute('''SELECT COALESCE(sum(cash) FILTER (WHERE unsettled),0) open_cash,
             COALESCE(sum(cash) FILTER (WHERE sent_today),0) daily_cash
        FROM (SELECT CASE WHEN i.state='filled' THEN i.actual_cost+i.actual_fee ELSE i.maximum_cash END cash,
             (i.state<>'filled' OR NOT COALESCE(g.payload->'tickets'->w.ticket_id->>'state'
                    IN ('win','loss','push','void'),false)) unsettled,
             (i.dispatched_at AT TIME ZONE 'America/New_York')::date
                 =(clock_timestamp() AT TIME ZONE 'America/New_York')::date sent_today
           FROM public.execution_order_intent i
           LEFT JOIN public.novig_paper_work w ON w.intent_id=i.id
           LEFT JOIN public.paper_price_audit_decision a ON (a.campaign_id,a.ticket_id)=(w.campaign_id,w.ticket_id)
           LEFT JOIN public.ev_experiment_game game ON game.id=a.game_id
           LEFT JOIN public.paper_first_decision_grade g
             ON (g.campaign_id,g.game_id,g.schedule_id,g.target_at,g.outcome_id)
               =(a.campaign_id,a.game_id,a.schedule_id,a.target_at,game.outcome_id)
           WHERE i.environment='novig_paper' AND i.connection_id=%s AND i.id<>%s AND i.dispatched_at IS NOT NULL
             AND i.state IN ('filled','open','partially_filled','queued','needs_reconciliation')) scoped''',
        (order['connection_id'], order['id'])).fetchone()
    if any(risk[key] is not None and exposure[field] + order['maximum_cash'] > Decimal(risk[key])
           for key, field in (('open_exposure_budget', 'open_cash'), ('daily_loss_limit', 'daily_cash'))):
        return 'paper_exposure_limit', send_by
    return None, send_by


def _save_skip(db, item, reason, evidence):
    db.execute('''UPDATE public.novig_paper_work SET skip_reason=%s,
        paper_evidence=COALESCE(%s,paper_evidence) WHERE campaign_id=%s AND ticket_id=%s''',
        (reason, Jsonb(evidence) if evidence else None, CAMPAIGN, item['ticket_id']))


def _execute(db, connector, adapter, item, stop):
    evidence = {}
    try:
        config, deadline = _authority(db, item)
        levels, paper_valid_until = resolve_paper(adapter, item['payload'], item['source_evidence'], evidence)
        plan = full_size(levels, evidence['fee_terms'], item['payload'], config['risk'])
        evidence['size'] = dict(plan, limit=str(plan['limit']))
        send_by = min(deadline, paper_valid_until)
        if _clock() >= send_by:
            raise Skip('paper_evidence_expired')
        intent_id = uuid5(NAMESPACE_URL, f"predict:novig-paper:{CAMPAIGN}:{item['ticket_id']}")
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
                    evidence_reference=item['ticket_id'], time_in_force='FOK')
            db.execute('''UPDATE public.novig_paper_work SET intent_id=%s,paper_evidence=%s
                WHERE campaign_id=%s AND ticket_id=%s''',
                (intent_id, Jsonb(evidence), CAMPAIGN, item['ticket_id']))
    except (Skip, execution.ExecutionStopped) as error:
        _save_skip(db, item, 'paper_stopped' if isinstance(error, execution.ExecutionStopped) else str(error), evidence)
        return
    except httpx.HTTPError:
        _save_skip(db, item, 'paper_catalog_or_book_unavailable', evidence)
        return
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError) as error:
        failure(__name__, 'paper_preflight', error)
        reason = 'paper_publication_stale' if str(error) == 'paper_publication_stale' else 'paper_evidence_unverified'
        _save_skip(db, item, reason, evidence)
        return

    def validate(connection, saved, latest_cutoff):
        return _validate(connection, item, saved, stop, latest_cutoff)

    order = execution.dispatch(connector, intent_id, adapter, validate=validate, send_by=send_by)
    if order['dispatched_at'] and order['state'] not in execution.FINAL:
        _reconcile(connector, intent_id, adapter)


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


def tick(connector=connect, *, adapter_factory=NovigPaper, stop=None):
    """Poll durable work under a session lock. Network I/O holds no SQL transaction."""
    stop = stop or Event()
    with connector() as db:
        db.execute("SET statement_timeout='4s'")
        if not db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS held",
                          ('novig-paper-automation:' + CAMPAIGN,)).fetchone()['held']:
            return
        pending = db.execute('''SELECT w.*,a.payload,a.target_at,a.schedule_id,a.decided_at,d.quote_expires_at,
                   i.dispatched_at,i.connection_id
            FROM public.novig_paper_work w
            JOIN public.paper_price_audit_decision a USING (campaign_id,ticket_id,game_id)
            JOIN public.paper_first_decision d USING (campaign_id,game_id,schedule_id,target_at)
            LEFT JOIN public.execution_order_intent i ON i.id=w.intent_id
            WHERE w.campaign_id=%s AND w.skip_reason IS NULL
              AND (i.state IS NULL OR i.state NOT IN ('filled','rejected','canceled'))
            ORDER BY (i.dispatched_at IS NULL), a.decided_at, w.ticket_id LIMIT 32''', (CAMPAIGN,)).fetchall()
        if not pending or stop.is_set():
            return
        try:
            adapter = adapter_factory()
        except (OSError, ValueError) as error:
            failure(__name__, 'paper_connection_unavailable', error)
            for item in pending:
                if not item['dispatched_at']:
                    _save_skip(db, item, 'paper_connection_unavailable', {})
            return
        for item in pending:
            if stop.is_set():
                break
            if item['dispatched_at']:
                if item['connection_id'] == adapter.connection_id:
                    _reconcile(connector, item['intent_id'], adapter)
            else:
                _execute(db, connector, adapter, item, stop)


def _wire(value):
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    return value


def results(db, campaign_id, tickets, *, audit=False):
    """Project committed execution evidence for a page of modeled tickets."""
    if campaign_id != CAMPAIGN or not tickets:
        return {}
    rows = db.execute('''SELECT w.ticket_id,w.intent_id,w.skip_reason,w.paper_evidence,
            i.market_id,i.outcome_id,i.limit_price,i.native_quantity,i.maximum_cash,i.time_in_force,
            i.dispatched_at,i.venue_order_id,i.filled_quantity,i.actual_cost,i.actual_fee,i.state,
            latest.evidence latest
        FROM public.novig_paper_work w LEFT JOIN public.execution_order_intent i ON i.id=w.intent_id
        LEFT JOIN LATERAL (SELECT evidence FROM public.execution_order_event e WHERE e.intent_id=i.id
            AND e.kind IN ('rejected','order_snapshot','needs_reconciliation')
            ORDER BY e.recorded_at DESC,e.event_key DESC LIMIT 1) latest ON true
        WHERE w.campaign_id=%s AND w.ticket_id=ANY(%s)''', (campaign_id, tickets)).fetchall()
    found = {}
    for row in rows:
        reason = row['skip_reason']
        latest = row.pop('latest') or {}
        source = row.pop('paper_evidence') if audit else None
        row.pop('paper_evidence', None)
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
        if row['filled_quantity']:
            payout = row['filled_quantity'] * execution.NATIVE_PAYOUT
            spent = row['actual_cost'] + row['actual_fee']
            view.update(average_price=str(row['actual_cost'] / payout), spent=str(spent), net_win_usd=str(payout-spent))
        if audit:
            events = db.execute('''SELECT event_key,kind,recorded_at,venue_order_id,venue_fill_id,evidence
                FROM public.execution_order_event WHERE intent_id=%s ORDER BY recorded_at,event_key''',
                (row['intent_id'],)).fetchall() if row['intent_id'] else []
            view.update(paper_evidence=source, events=[{k: _wire(v) for k, v in event.items()} for event in events])
        found[row['ticket_id']] = view
    return found


def read_result(db, campaign_id, ticket_id):
    from .workspace import UnknownSelection

    value = results(db, campaign_id, [ticket_id], audit=True).get(ticket_id)
    if not value:
        raise UnknownSelection('No Novig Paper attempt for this ticket.')
    return value


def main():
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
