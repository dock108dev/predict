"""Read and commit each live T−10 occurrence independently."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import timedelta
from fractions import Fraction as F
from sqlite3 import Error as JournalError
from time import sleep

from psycopg import DataError
from psycopg.errors import LockNotAvailable, QueryCanceled, SerializationFailure
from psycopg.types.json import Jsonb

from app.storage import paper_t10_trail, pregame_clock
from app.collection.odds_http import BudgetStop
from app.collection.runtime_status import AUTHORITY_LOCK, RUNTIME_LOCK
from app.comparison.event_links import provider_key
from app.comparison.execution_contract import expected
from app.comparison.experiment_depth_execution import evaluate_at_posted_profit
from app.comparison.native_observation import revision as book_revision, stream_witness
from app.diagnostics import failure
from app.storage.native_trading import PUBLICATION_LOCK
from app.storage.native_trading_paper import current_paper_revision, paper_offers
from app.storage.native_trading_values import dashboard_execution_until, verified_main_line
from app.storage.pregame_known_withdrawals import phase_closed
from app.storage.store import hashed, stamp

from . import experiment, paper, paper_depth, records
from .paper_ledger import DECISION_GRACE, reference_math


READ_WINDOW = timedelta(seconds=10)
STATUS_WINDOW = timedelta(minutes=30)
DISPATCH_LOCK = 120140
OCCURRENCE_WORKERS = 6
AUTHORITY_RETRY_SECONDS = 0.04
EXECUTION_RULE = 'dashboard-win-target-no-fees-1'
NET_EXECUTION_RULE = 'dashboard-win-target-after-fees-1'


# Book summary mirrors the offer's active flag in the publication transaction.
# Order these small heads first so the audit can stop at the first valid one
# for each occurrence instead of sorting every offer's schedule and role JSON.
AUDIT_PUBLISHED = '''WITH recent_books AS MATERIALIZED (
        SELECT offer_id,sgo_event_id,sgo_start,league,active
        FROM public.native_trading_book_summary
        WHERE sgo_start>%(at)s+%(lead)s-%(status_window)s AND sgo_start<=%(at)s+%(lead)s+%(skew)s
          AND sgo_event_id IS NOT NULL
    ), occurrences_in_scope AS (
        SELECT DISTINCT sgo_event_id,sgo_start FROM recent_books
    ), published AS MATERIALIZED (
        SELECT DISTINCT ON (p.sgo_event_id) p.sgo_event_id AS source_event_id,
            p.sgo_start AS starts_at,head.league,
            NULL::jsonb AS native_event,NULL::jsonb AS roles,NULL::jsonb AS source_event
        FROM occurrences_in_scope p
        LEFT JOIN public.current_event e ON e.provider='sportsgameodds' AND e.native_event_id=p.sgo_event_id
        JOIN LATERAL (
            SELECT b.league
            FROM (SELECT offer_id,league,active FROM recent_books
                  WHERE (sgo_event_id,sgo_start)=(p.sgo_event_id,p.sgo_start)
                  ORDER BY active DESC,offer_id) b
            JOIN LATERAL (
                SELECT 1 FROM public.native_trading_offer o
                WHERE o.id=b.offer_id AND o.starts_at>%(at)s+%(lead)s-%(status_window)s
                  AND o.published_at<=%(at)s AND o.game_link->>'status'='matched'
                  AND o.discovered_at<=p.sgo_start-%(lead)s+%(window)s
                LIMIT 1
            ) admitted ON true
            ORDER BY b.active DESC,b.offer_id
            LIMIT 1
        ) head ON true
        WHERE NOT COALESCE((e.scheduled_start::timestamptz<>p.sgo_start OR
            (p.sgo_start>%(at)s AND ''' + phase_closed('e') + ''')),false)
        ORDER BY p.sgo_event_id,p.sgo_start DESC
    )'''

DISPATCH_PUBLISHED = ('''WITH published AS MATERIALIZED (
        SELECT DISTINCT ON (b.sgo_event_id) b.sgo_event_id AS source_event_id,b.sgo_start AS starts_at,
            b.league,o.record->'event' AS native_event,o.game_link->'roles' AS roles,
            e.facts AS source_event
        FROM public.native_trading_offer o
        JOIN public.native_trading_book_summary b ON b.offer_id=o.id
        LEFT JOIN public.current_event e ON e.provider='sportsgameodds' AND e.native_event_id=b.sgo_event_id
        WHERE o.starts_at>(%(at)s) AND b.sgo_start>(%(at)s)
          AND b.sgo_start<=%(at)s+%(lead)s+%(skew)s
          AND (%(event)s::text IS NULL OR b.sgo_event_id=%(event)s)
          AND o.published_at<=%(at)s AND o.game_link->>'status'='matched'
          AND NOT COALESCE((e.scheduled_start::timestamptz<>b.sgo_start OR ('''
    + phase_closed('e') + ''')),false)
        ORDER BY b.sgo_event_id,b.sgo_start DESC,o.active DESC,o.id
    )''')


class ScheduleBusy(Exception):
    pass


class QuoteAuthorityBusy(Exception):
    pass


def _due(db, at, *, audit=False, game=None):
    decision_join = '''LEFT JOIN LATERAL (
        SELECT count(*) AS committed, min(decided_at) AS decided_at,
            bool_or(state IN ('trade','pass')) AS selected,
            bool_or(state='deadline_miss') AS missed,
            count(*) FILTER (WHERE state='trade') AS traded,
            count(*) FILTER (WHERE state='pass') AS passed,
            count(*) FILTER (WHERE state='evidence_failure') AS evidence_failures,
            count(*) FILTER (WHERE reason='dashboard_offer_seen_unqualified'
                OR (reason='dashboard_offers_unavailable' AND payload#>'{board,observed}' IS NOT NULL))
                AS observed_unqualified,
            count(*) FILTER (WHERE reason='dashboard_sizing_failed') AS sizing_failed
        FROM public.paper_first_decision decision
        WHERE (decision.campaign_id,decision.game_id)=(c.id,d.game_id)
            AND (decision.schedule_id=d.schedule_id OR decision.target_at=d.target_at)
    ) saved ON true''' if audit else ''
    live_net = "c.payload->>'depth_policy'=%(live_net)s"
    window = ('d.target_at>=%(at)s-%(status_window)s' if audit else
              f'({live_net} OR d.target_at+%(window)s>=%(at)s OR d.deadline_at+%(finish)s<%(at)s)')
    pending = '' if audit else '''AND NOT EXISTS (SELECT 1 FROM public.paper_first_decision decision
        WHERE (decision.campaign_id,decision.game_id)=(c.id,d.game_id)
            AND (decision.schedule_id=d.schedule_id OR decision.target_at=d.target_at))'''
    published = AUDIT_PUBLISHED if audit else DISPATCH_PUBLISHED
    event, start = game if game else (None, None)
    return db.execute(published + ''', occurrences AS (
        SELECT p.*,g.id AS game_id,g.schedule_id AS tracked_schedule_id,g.state AS tracked_state,
            CASE WHEN (g.event->>'starts_at')::timestamptz=p.starts_at AND g.state<>'cancelled'
                 THEN g.schedule_id END AS schedule_id,
            left(COALESCE(p.source_event->>'title',p.native_event->>'title',p.source_event_id),160) AS title,
            false AS source_only,false AS invalidated
        FROM published p LEFT JOIN public.ev_experiment_game g
            ON g.provider='sportsgameodds' AND g.source_event_id=p.source_event_id
        UNION ALL
        SELECT g.source_event_id,(g.event->>'starts_at')::timestamptz,g.event->>'league',
            NULL::jsonb,NULL::jsonb,NULL::jsonb,g.id,g.schedule_id,g.state,g.schedule_id,
            left(g.event->>'title',160),false,
            COALESCE(e.scheduled_start::timestamptz<>(g.event->>'starts_at')::timestamptz OR
                     (g.event->>'starts_at')::timestamptz>%(at)s AND ''' + phase_closed('e') + ''',false)
        FROM public.ev_experiment_game g
        LEFT JOIN public.current_event e ON e.provider=g.provider AND e.native_event_id=g.source_event_id
        WHERE g.provider='sportsgameodds' AND g.state<>'cancelled'
            AND (%(event)s::text IS NULL OR g.source_event_id=%(event)s)
            AND NOT EXISTS (SELECT 1 FROM published p WHERE p.source_event_id=g.source_event_id
                AND p.starts_at=(g.event->>'starts_at')::timestamptz)
        UNION ALL
        SELECT e.native_event_id,e.scheduled_start::timestamptz,e.competition,NULL::jsonb,
            jsonb_build_object('home',e.facts->>'home','away',e.facts->>'away'),e.facts,
            g.id,g.schedule_id,g.state,NULL,left(COALESCE(e.facts->>'title',e.native_event_id),160),true,false
        FROM public.current_event e
        LEFT JOIN public.ev_experiment_game g ON (g.provider,g.source_event_id)=(e.provider,e.native_event_id)
        WHERE e.provider='sportsgameodds' AND (%(event)s::text IS NULL OR e.native_event_id=%(event)s)
            AND e.scheduled_start::timestamptz>%(at)s+%(lead)s-%(status_window)s
            AND e.scheduled_start::timestamptz<=%(at)s+%(lead)s+%(skew)s
            AND e.facts->>'home' IS NOT NULL AND e.facts->>'away' IS NOT NULL
            AND NOT COALESCE((''' + phase_closed('e') + ''') AND e.scheduled_start::timestamptz>%(at)s,false)
            AND NOT EXISTS (SELECT 1 FROM published p WHERE p.source_event_id=e.native_event_id)
            AND (g.id IS NULL OR (g.event->>'starts_at')::timestamptz<>e.scheduled_start::timestamptz)
    ), timed AS (
        SELECT occurrence.*,COALESCE(clock.starts_at,occurrence.starts_at) AS pregame_start
        FROM occurrences occurrence LEFT JOIN public.pregame_clock clock
            ON (clock.source_event_id,clock.source_starts_at)=(occurrence.source_event_id,occurrence.starts_at)
    ), due AS (
        SELECT *,pregame_start-%(lead)s AS target_at,pregame_start-%(lead)s+%(capture_window)s AS deadline_at
        FROM timed
    )
    SELECT CASE WHEN ''' + live_net + ''' THEN d.pregame_start ELSE d.deadline_at END AS decision_deadline,
        CASE WHEN ''' + live_net + ''' THEN d.pregame_start ELSE d.target_at+%(window)s END AS read_until,
        ''' + ('d.target_at,saved.*' if audit else 'd.*,c.id AS campaign_id,c.payload AS config') + '''
    FROM due d
    JOIN public.paper_campaign c ON (d.starts_at AT TIME ZONE 'America/New_York')::date
        BETWEEN (c.payload->>'start_date')::date AND (c.payload->>'end_date')::date
    CROSS JOIN public.paper_first_decision_epoch epoch
    LEFT JOIN public.paper_campaign_retirement retired ON retired.campaign_id=c.id
    ''' + decision_join + '''
    WHERE epoch.singleton AND d.target_at>=epoch.board_active_at AND d.target_at<=%(at)s AND ''' + window + '''
        AND (%(start)s::timestamptz IS NULL OR d.starts_at=%(start)s)
        AND c.payload->'leagues' ? d.league
        AND (CASE WHEN ''' + live_net + ''' THEN
            GREATEST(c.created_at,(c.payload->>'prospective_start_at')::timestamptz)<d.pregame_start
            AND GREATEST(c.created_at,(c.payload->>'prospective_start_at')::timestamptz)<=%(at)s
            AND (retired.cutoff_at IS NULL OR LEAST(%(at)s,d.pregame_start)<=retired.cutoff_at
                AND (d.pregame_start<=%(at)s OR %(at)s<retired.cutoff_at))
            ELSE c.payload->>'depth_policy'=%(policy)s AND NOT d.source_only AND NOT d.invalidated
                AND d.target_at>=(c.payload->>'prospective_start_at')::timestamptz AND c.created_at<=d.target_at
                AND (retired.cutoff_at IS NULL OR d.target_at<retired.cutoff_at) END)
        AND NOT EXISTS (SELECT 1 FROM public.paper_campaign revision WHERE revision.payload->>'supersedes'=c.id)
        ''' + pending + '''
    ORDER BY (d.target_at+%(window)s>=%(at)s) DESC,d.target_at,d.source_event_id,c.created_at,c.id''',
        dict(at=at, live_net=paper_depth.LIVE_NET_POLICY, lead=timedelta(seconds=experiment.LATE_SECONDS),
             skew=pregame_clock.KICKOFF_TOLERANCE,
             capture_window=timedelta(seconds=experiment.LATE_TOLERANCE_SECONDS),
             window=READ_WINDOW, finish=DECISION_GRACE, status_window=STATUS_WINDOW,
             policy=paper_depth.NATIVE_CAMPAIGN_POLICY, event=event, start=start)).fetchall()


def dispatch_progress(db, at):
    """Reconcile candidate occurrences against committed decisions for operations."""
    rows = _due(db, at, audit=True)
    waiting = sum(row['committed'] == 0 and at <= row['read_until'] for row in rows)
    awaiting_commit = sum(row['committed'] == 0 and row['read_until'] < at
                          <= row['decision_deadline'] + DECISION_GRACE for row in rows)
    missing = sum(row['committed'] == 0 for row in rows) - waiting - awaiting_commit
    last_commit = max((row['decided_at'] for row in rows if row['decided_at']), default=None)
    return dict(due=len(rows), waiting=waiting, awaiting_commit=awaiting_commit, missing=missing,
                committed=sum(row['committed'] for row in rows),
                duplicates=sum(max(0, row['committed'] - 1) for row in rows),
                missed=sum(bool(row['missed']) for row in rows),
                selected=sum(bool(row['selected']) for row in rows),
                traded=sum(row['traded'] for row in rows), passed=sum(row['passed'] for row in rows),
                evidence_failures=sum(row['evidence_failures'] for row in rows),
                observed_unqualified=sum(row['observed_unqualified'] for row in rows),
                sizing_failed=sum(row['sizing_failed'] for row in rows),
                last_decision_at=last_commit.isoformat() if last_commit else None,
                window_seconds=int(STATUS_WINDOW.total_seconds()))


def _bind_schedule(db, row, at):
    """Give a published occurrence an immutable grading link if Data has none."""
    if row["schedule_id"]:
        return row["game_id"], row["schedule_id"]
    source, roles = row["source_event"] or {}, row["roles"] or {}
    identity = row["source_event_id"]
    event = dict(provider="sportsgameodds", source_event_id=identity,
                 league=row["league"], starts_at=row["starts_at"], title=row["title"],
                 home=source.get("home") or roles.get("home"), away=source.get("away") or roles.get("away"),
                 status=source.get("status") or {}, source_received_at=source.get("received_at"))
    try:
        event["event_id"] = hashed(provider_key("sportsgameodds", dict(
            id=identity, competition=row["league"], home=event["home"], away=event["away"])))
        with db.transaction():
            # Follow the ordinary evidence writer's lock order. A protected
            # capture can defer new metadata without blocking existing links.
            if not db.execute('''SELECT CASE WHEN pg_try_advisory_xact_lock(%s)
                THEN CASE WHEN pg_try_advisory_xact_lock(%s)
                    THEN pg_try_advisory_xact_lock(%s) ELSE false END
                ELSE false END AS held''',
                (records.CURRENT_LOCK, records.LOCK, experiment.LOCK)).fetchone()["held"]:
                raise ScheduleBusy
            return experiment.record_board_schedule(db, event, row if row["game_id"] else None, at=at)
    except ScheduleBusy:
        return None
    except (ValueError, OSError, BudgetStop) as error:
        if not isinstance(error, BudgetStop) and not records._retention_failure(error) and str(error) not in (
            "Exact provider event and roles required", "experiment_event_identity_changed",
        ):
            raise
        failure(__name__, 'paper_occurrence_link', error)
        return None


def _slot(family):
    return 'total' if family == 'total' else 'side'


def _occupied(db, game_id):
    blocked = set()
    for row in db.execute('''SELECT ticket->>'family' AS family
        FROM public.paper_first_decision d CROSS JOIN LATERAL jsonb_array_elements(d.payload->'tickets') ticket
        WHERE d.game_id=%s AND d.state='trade' ''', (game_id,)):
        if not row['family']:
            return {'side', 'total'}
        blocked.add(_slot(row['family']))
    return blocked


def _has_placed_bet(db, row, selections):
    if not selections:
        return False
    aliases = {('sportsgameodds', row['source_event_id'])}
    aliases.update((value['venue'], value['native_event_id']) for value in db.execute('''
        SELECT DISTINCT o.venue,o.native_event_id
        FROM public.native_trading_book_summary b JOIN public.native_trading_offer o ON o.id=b.offer_id
        WHERE b.sgo_event_id=%s AND b.sgo_start=%s AND o.game_link->>'status'='matched'
    ''', (row['source_event_id'], row['starts_at'])))
    roles = row['roles'] or {}
    game_key = ('pregame:' + hashed([row['league'], row['starts_at'].isoformat(), roles['home'], roles['away']])
                if roles.get('home') and roles.get('away') else None)
    for leg in selections:
        source = leg.get('source') or leg.get('native_source') or {}
        if ((source.get('provider', leg.get('venue')), source.get('native_event_id')) in aliases
                or (game_key and leg.get('game_key') == game_key)
                or (leg.get('game') and leg['game'].casefold() == row['title'].casefold()
                    and stamp(leg['kickoff']) == row['starts_at'])):
            return True
    return False


def in_final_pregame_window(starts_at, at):
    return starts_at - timedelta(seconds=experiment.LATE_SECONDS) <= at < starts_at


def _within_read_window(row, at):
    if row['config'].get('depth_policy') == paper_depth.LIVE_NET_POLICY:
        return in_final_pregame_window(row['decision_deadline'], at)
    return at <= row['target_at'] + READ_WINDOW


def _ticket(row, offer, at, *, rejections=None):
    revision = offer['snapshot_id']
    quote, book, reference = (offer[name] for name in ('quote', 'book', 'reference'))
    fees = row['config'].get('depth_policy') == paper_depth.LIVE_NET_POLICY
    is_main = verified_main_line(quote['line_role'], reference)
    if fees and (not is_main or quote['period'] != 'full_game'
                 or quote['family'] not in ('moneyline', 'spread', 'total')):
        if rejections is not None:
            rejections['unverified_main_line'] += 1
        return None
    limits = [row['starts_at'], stamp(quote['kickoff'])]
    if fees:
        if lifecycle := offer.get('lifecycle_until') or book.get('lifecycle_valid_until'):
            limits.append(stamp(lifecycle))
    else:
        limits.append(offer['reference_valid_until'])
        if execution_until := dashboard_execution_until(book):
            limits.append(execution_until)
        if lifecycle := book.get('lifecycle_valid_until'):
            limits.append(stamp(lifecycle))
    until = min(limits)
    depth = evaluate_at_posted_profit(dict(book, valid_until=until.isoformat(), reason=None), at=at,
        target=row['config']['target_profit_usd'], expected=expected(offer['record']),
        probability=reference['probability'], fees_enabled=fees)
    if (not depth.get('eligible') or F(depth['modeled_net_ev']) < F(row['config']['minimum_ev'])
            or F(depth['modeled_win_profit_usd']) < F(row['config']['target_profit_usd'])):
        if rejections is not None:
            reason = depth.get('reason')
            rejection = ('insufficient_size' if reason in ('insufficient_displayed_size', 'confirmed_empty', 'truncated')
                         else 'fees_or_terms_unverified' if reason else 'ev_below_minimum')
            rejections[rejection] += 1
        return None
    if fees and (F(depth['modeled_net_ev']) == F(row['config']['minimum_ev'])
                 or not F(1, 4) <= F(depth['limit_price']) <= F(3, 4)
                 or F(depth['limit_price']) != F(quote['posted']['native_price_probability'])):
        if rejections is not None:
            rejections['ev_below_minimum' if F(depth['modeled_net_ev']) == F(row['config']['minimum_ev'])
                       else 'odds_outside_range'] += 1
        return None
    ticket = dict(id=hashed([row['campaign_id'], row['target_at'].isoformat(), revision, quote['id']]),
                frozen_quote_id=revision, game_id=row['game_id'], venue=quote['venue'], family=quote['family'],
                side=quote['side'], line=quote['line'], period=quote['period'], label=quote['selection_label'],
                posted_odds=quote['display']['posted_odds'], probability=reference['probability'],
                fair_odds=reference.get('fair_odds'),
                reference_math=reference_math(reference),
                ev=depth['modeled_net_ev'], stake_usd=paper.money(depth['modeled_stake_usd']),
                cash_commitment_usd=depth['modeled_stake_usd'], win_profit_usd=paper.money(depth['modeled_win_profit_usd']),
                returns=dict(win=depth['modeled_win_receipt_usd'], loss='0'),
                evidence=dict(posted_probability=quote['posted']['native_price_probability'],
                              native_quantity=depth['modeled_native_quantity'],
                              book_received_at=book['received_at'],
                              book_revision=book.get('revision'),
                              reference_as_of=quote.get('reference_as_of'),
                              posted_purchase_depth_usd=depth['at_price_liquidity']['total_purchase_usd']),
                execution_rule=EXECUTION_RULE, contract_id=quote['id'], market_id=quote['market_id'],
                portfolio_selection={'line_role': 'main' if is_main else 'alternate'},
                quote_expires_at=until.isoformat())
    if fees:
        ticket.update(execution_rule=NET_EXECUTION_RULE, fee_usd=depth['modeled_fee_usd'],
                      fee_is_upper_bound=depth['fee_is_upper_bound'],
                      fee_model=book['fee'].get('model'))
        ticket['returns']['loss'] = str(F(depth['modeled_stake_usd']) + F(depth['modeled_loss_usd']))
        ticket['evidence'].update(quote_deadline_basis='pregame_lifecycle',
                                  receipt_valid_until=book.get('valid_until'), book_revision=book_revision(book))
    return ticket


def _save(db, row, state, reason, at, tickets=(), offers=None, *, sizing_errors=0, observation=None):
    expires = min((stamp(ticket['quote_expires_at']) for ticket in tickets), default=None)
    fees = row['config'].get('depth_policy') == paper_depth.LIVE_NET_POLICY
    deadline = row.get('decision_deadline', row['deadline_at'])
    payload = dict(title=row['title'], league=row['league'], tickets=list(tickets),
                   source='dashboard', fees_included=fees)
    if fees:
        payload['decision_policy'] = paper_depth.LIVE_NET_POLICY
        if tickets:
            payload['quote_deadline_basis'] = 'pregame_lifecycle'
        evidence = (paper_t10_trail.window_evidence(db, row) or {}).get('window_evidence') or {}
        # The complete assessment freezes in its own row with this decision.
        # Keep the decision's separately bounded payload available for the ticket.
        if tickets:
            payload['window_evidence'] = dict(state='observed', checked_at=evidence.get('checked_at'))
        else:
            payload['window_evidence'] = {name: evidence[name] for name in
                ('checked_at', 'assessment', 'reasons', 'latest_read_failure', 'latest_disposition')
                if name in evidence} or {'state': 'unobserved'}
    if offers is not None:
        payload['board'] = dict(offers=max(offers.offers, bool(observation)), usable=offers.usable)
        if sizing_errors:
            payload['board']['sizing_errors'] = sizing_errors
        if offers.example:
            payload['board'].update(offers.example)
        if observation is None:
            chosen = [offer for offer in offers.candidates
                      if tickets and offer['snapshot_id'] == tickets[0]['frozen_quote_id']]
            observation = _latest_observation(chosen or offers.witnesses, at)
        if state == 'evidence_failure' and observation:
            payload['board'].update(offer_id=observation['offer_id'], revision=observation['revision'],
                                    observed=observation)
    elif at is not None:
        payload['board'] = dict(read_error=reason)
    saved = db.execute('''WITH decision AS MATERIALIZED (SELECT clock_timestamp() AS at)
      INSERT INTO public.paper_first_decision(campaign_id,game_id,schedule_id,target_at,deadline_at,
        board_read_at,decided_at,state,reason,quote_expires_at,payload)
      SELECT %(campaign_id)s,%(game_id)s,%(schedule_id)s,%(target_at)s,%(deadline_at)s,
        %(observed)s,decision.at,%(state)s,%(reason)s,%(expires)s,%(payload)s FROM decision
      WHERE CASE WHEN %(fees)s THEN
          CASE WHEN %(observed)s::timestamptz IS NULL THEN decision.at>=%(deadline_at)s
               ELSE decision.at<%(deadline_at)s AND COALESCE(decision.at<%(expires)s,true) END
        ELSE %(state)s='deadline_miss' OR decision.at<=%(deadline_at)s+%(finish)s END
      ON CONFLICT DO NOTHING RETURNING decided_at''', dict(
        row, observed=at, state=state, reason=reason, expires=expires, fees=fees, deadline_at=deadline,
        payload=Jsonb(payload), finish=DECISION_GRACE)).fetchone()
    if saved:
        paper_t10_trail.record_decision(db, row, decided_at=saved['decided_at'], at=at,
                                       state=state, reason=reason, observation=observation)
    return int(saved is not None)


def _latest_observation(offers, at):
    observed = []
    for offer in offers:
        try:
            quote, book = offer['quote'], offer['book']
            price, received = quote['display'].get('posted_odds'), book.get('received_at')
            if not price or not received or quote['book_status'] == 'withdrawn':
                continue
            valid = book.get('valid_until') or quote.get('execution_valid_until')
            execution_until = dashboard_execution_until(book)
            started, status = paper_t10_trail.receipt_facts(book)
            received_at = stamp(received)
            observation = dict(offer_id=quote['id'], revision=offer['snapshot_id'],
                               venue=quote['venue'], family=quote['family'], selection_label=quote['selection_label'],
                               line=quote['line'], posted_odds=price, received_at=received,
                               market_id=book.get('market_id'), offer_published_at=offer['published_at'].isoformat(),
                               request_started_at=started, http_status=status, valid_until=valid,
                               confirmation_until=valid,
                               confirmation_state=('expired' if not offer.get('observed') and execution_until
                                                   and execution_until <= at else 'current'),
                               reason=quote.get('eligibility_reason') or quote['liquidity'].get('reason'))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        observed.append((received_at, observation))
    return max(observed, key=lambda item: item[0], default=(None, None))[1]


def _read_occurrence(db, game, rows, at, *, observed=False):
    minimum = min(F(row['config']['minimum_ev']) for row in rows)
    try:
        # A canceled statement invalidates its savepoint, leaving the
        # occurrence transaction available to record the failed read.
        with db.transaction():
            options = {'observed': True} if observed else {}
            offers = paper_offers(db, game=game, at=at, minimum_ev=minimum, **options)
            observation = (paper_t10_trail.committed_observations(db, [game], at=at).get(game)
                           if not observed and not offers.usable else None)
        return offers, observation, None
    except QueryCanceled as error:
        reason = ('dashboard_evidence_read_timeout' if 'statement timeout' in (error.diag.message_primary or '')
                  else 'dashboard_evidence_read_cancelled')
        failure(__name__, reason, error)
        return None, None, reason
    except (DataError, AttributeError, KeyError, ValueError, ArithmeticError, TypeError) as error:
        failure(__name__, 'dashboard_evidence_malformed', error)
        return None, None, 'dashboard_evidence_malformed'


def _lock_current_quote(db, row, offer, *, lock_aliases=False):
    # Keep unrelated venue publications out of the decision's critical path.
    # Freeze new links for journal aliases and this game's clock through commit.
    stream = stream_witness(offer['book'])
    locks = [(records.CURRENT_LOCK, 'current_input_writer')]
    if lock_aliases:
        locks.insert(0, (PUBLICATION_LOCK, 'native_publication_writer'))
    if stream:
        locks.extend(((AUTHORITY_LOCK, 'runtime_authority_writer'), (RUNTIME_LOCK + 1, 'stream_authority_writer')))
    with db.transaction():
        for lock, owner in locks:
            if not db.execute('SELECT pg_try_advisory_xact_lock_shared(%s) AS held', (lock,)).fetchone()['held']:
                raise QuoteAuthorityBusy(owner)
        if not db.execute('SELECT pg_try_advisory_xact_lock_shared(%s,hashtext(%s)) AS held',
                          (pregame_clock.CLOCK_LOCK, row['source_event_id'])).fetchone()['held']:
            raise QuoteAuthorityBusy('pregame_clock_writer')
        try:
            db.execute('SELECT id FROM public.native_trading_offer WHERE id=%s FOR SHARE NOWAIT', (offer['offer_id'],))
        except LockNotAvailable as exc:
            raise QuoteAuthorityBusy('exact_offer_writer') from exc
        if stream or offer['book']['venue'] == 'novig':
            db.execute('SELECT singleton FROM public.data_runtime WHERE singleton FOR SHARE')
        if stream:
            db.execute('''SELECT id FROM public.data_runtime_command
                WHERE action IN ('stop','pause') AND created_at>=%s FOR SHARE''', (offer['book']['received_at'],))
        now, kickoff = db.execute("""SELECT clock_timestamp() AS at, COALESCE(
            (SELECT starts_at FROM public.pregame_clock WHERE (source_event_id,source_starts_at)=(%s,%s)),%s
        ) AS kickoff""", (row['source_event_id'], row['starts_at'], row['starts_at'])).fetchone().values()
        return (kickoff == row['decision_deadline'] and _within_read_window(row, now) and current_paper_revision(
            db, game=(row['source_event_id'], row['starts_at']), offer=offer, at=now))


def _confirm_current_quote(db, row, offer, *, lock_aliases, retry=True):
    for attempt in range(2 if retry else 1):
        try:
            if _lock_current_quote(db, row, offer, lock_aliases=lock_aliases):
                return None, 'current'
            return 'offer_invalidated', 'offer_invalidated'
        except (QuoteAuthorityBusy, LockNotAvailable) as exc:
            owner = str(exc) if isinstance(exc, QuoteAuthorityBusy) else 'runtime_or_stream_writer'
            if not retry or attempt or not _within_read_window(
                    row, experiment.utc()+timedelta(seconds=AUTHORITY_RETRY_SECONDS)):
                return 'publication_busy', owner
        except QueryCanceled:
            return 'dashboard_evidence_read_timeout', 'dashboard_evidence_read_timeout'
        sleep(AUTHORITY_RETRY_SECONDS)


def _record_assessment(db, row, clocks, offers, qualified, rejections, examples, *,
                       state='observed', selected=None, authority=None):
    assessment = dict(state=state)
    if offers is not None:
        assessment.update(matched=offers.offers, with_reference=offers.usable, main=offers.verified_main,
                          qualified=qualified, example={'revision': offers.example['revision']} if offers.example else None)
    if selected:
        book, reference = selected['book'], selected['reference']
        assessment['selected'] = dict(offer_id=selected['offer_id'], revision=selected['snapshot_id'],
                                      book_revision=book_revision(book),
                                      book_received_at=book.get('received_at'), reference_book=reference.get('book'),
                                      reference_as_of=selected['quote'].get('reference_as_of'),
                                      authority=authority)
    if 'assessed_at' not in clocks:
        clocks = dict(clocks, assessed_at=db.execute('SELECT clock_timestamp() AS at').fetchone()['at'])
    reasons = {reason: dict(count=count, revision=examples.get(reason)) for reason, count in rejections.items()}
    paper_t10_trail.record_window_evidence(db, row, assessment, reasons, clocks=clocks)


def _write_occurrence(db, rows, at, offers, observation, read_error, *,
                      live_sample=None, guard=None, identity=None, clocks):
    # Refresh the capacity check after evidence reads, immediately before the
    # occurrence can add schedule, decision, or trail records.
    experiment._storage_runway(db, len(rows) * 5120)
    identity = identity or _bind_schedule(db, rows[0], at)
    if not identity:
        return 0
    game_id, schedule_id = identity
    live = any(_within_read_window(row, at) for row in rows)
    blocked = _occupied(db, game_id) if live else set()
    legacy_sample = offers, observation, read_error
    journal = None
    count = 0
    for row in rows:
        row = dict(row, game_id=game_id, schedule_id=schedule_id)
        fees = row['config'].get('depth_policy') == paper_depth.LIVE_NET_POLICY
        offers, observation, read_error = live_sample if fees and live_sample is not None else legacy_sample
        if fees and row['invalidated']:
            _record_assessment(db, row, clocks, None, 0, {'offer_invalidated': 1}, {}, state='invalidated')
            count += _save(db, row, 'pass', 'pregame_game_invalidated', at if _within_read_window(row, at) else None)
            continue
        if not _within_read_window(row, at):
            if fees:
                count += _save(db, row, 'pass', 'pregame_window_closed_without_trade', None)
                continue
            count += _save(db, row, 'deadline_miss', 'dashboard_read_window_missed', None)
            continue
        if fees and blocked:
            _record_assessment(db, row, clocks, offers, 0, {'game_occupied': 1}, {}, state='occupied')
            count += _save(db, row, 'pass', 'game_already_has_recorded_bet', at)
            continue
        if read_error:
            if fees:
                _record_assessment(db, row, clocks, None, 0, {read_error: 1}, {}, state='read_failed')
            else:
                count += _save(db, row, 'evidence_failure', read_error, at)
            continue

        candidates = []
        sizing_errors = offers.malformed
        rejections = Counter(offers.rejections) if fees else None
        examples = dict(offers.examples) if fees else None
        for offer in offers.candidates:
            previous = set(rejections) if fees else None
            try:
                ticket = _ticket(row, offer, at, rejections=rejections) if fees else _ticket(row, offer, at)
            except (AttributeError, KeyError, ValueError, ArithmeticError, TypeError):
                sizing_errors += 1
                continue
            if ticket and _slot(ticket['family']) not in blocked:
                candidates.append(ticket)
            if fees:
                for reason in rejections.keys() - previous:
                    examples[reason] = offer['snapshot_id']
        if fees:
            if sizing_errors:
                rejections['dashboard_sizing_failed'] += sizing_errors
            assessed = dict(clocks, assessed_at=db.execute('SELECT clock_timestamp() AS at').fetchone()['at'])
            if not candidates:
                if not offers.offers:
                    rejections['no_accepted_offer'] = 1
                _record_assessment(db, row, assessed, offers, 0, rejections, examples)
                continue
            selected = [min(candidates, key=paper.best_order)]
            winning_offer = next(offer for offer in offers.candidates
                                 if offer['snapshot_id'] == selected[0]['frozen_quote_id'])
            try:
                from app.dashboard.bet_journal import Journal
                candidate_journal = journal or Journal()
                check_aliases = any(leg.get('league') == row['league']
                                    for leg in candidate_journal.placed_selections())
            except (JournalError, OSError, AttributeError, KeyError, TypeError, ValueError) as error:
                failure(__name__, 'paper_placed_bets_unavailable', error)
                rejections['journal_read_failed'] += 1
                _record_assessment(db, row, assessed, offers, len(candidates), rejections, examples,
                                   selected=winning_offer, authority='journal_read_failed')
                continue
            rejected, authority = _confirm_current_quote(
                db, row, winning_offer, lock_aliases=check_aliases)
            if rejected:
                rejections[rejected] += 1
                examples[rejected] = winning_offer['snapshot_id']
                _record_assessment(db, row, assessed, offers, len(candidates), rejections, examples,
                                   selected=winning_offer, authority=authority)
                continue
            try:
                # Hold the SQLite write reservation only after the potentially
                # slow SQL recheck. Reread placements under the guard.
                if journal is None:
                    guard.enter_context(candidate_journal.placement_guard())
                    journal = candidate_journal
                placed = [leg for leg in journal.placed_selections() if leg.get('league') == row['league']]
                if placed and not check_aliases:
                    rejected, authority = _confirm_current_quote(
                        db, row, winning_offer, lock_aliases=True, retry=False)
                    if rejected:
                        rejections[rejected] += 1
                        examples[rejected] = winning_offer['snapshot_id']
                        _record_assessment(db, row, assessed, offers, len(candidates), rejections, examples,
                                           selected=winning_offer, authority=authority)
                        continue
                already_placed = _has_placed_bet(db, row, placed)
            except (JournalError, OSError, AttributeError, KeyError, TypeError, ValueError) as error:
                failure(__name__, 'paper_placed_bets_unavailable', error)
                rejections['journal_read_failed'] += 1
                _record_assessment(db, row, assessed, offers, len(candidates), rejections, examples,
                                   selected=winning_offer, authority='journal_read_failed')
                continue
            if already_placed:
                rejections['game_occupied'] += 1
                _record_assessment(db, row, assessed, offers, len(candidates), rejections, examples,
                                   state='occupied', selected=winning_offer, authority='game_occupied')
                count += _save(db, row, 'pass', 'game_already_has_recorded_bet', at)
                continue
            _record_assessment(db, row, assessed, offers, len(candidates), rejections, examples,
                               selected=winning_offer, authority='current')
        else:
            selected = paper.best_tickets(candidates, row['config']['portfolio_rule'])
        if selected:
            for ticket in selected:
                del ticket['portfolio_selection']
            added = _save(db, row, 'trade', 'qualified_dashboard_trade', at, selected, offers,
                          sizing_errors=sizing_errors)
            if added:
                blocked.update(_slot(ticket['family']) for ticket in selected)
        elif sizing_errors:
            added = _save(db, row, 'evidence_failure', 'dashboard_sizing_failed', at,
                          offers=offers, sizing_errors=sizing_errors)
        elif offers.usable:
            added = _save(db, row, 'pass', 'no_nonconflicting_dashboard_trade', at, offers=offers)
        else:
            added = _save(db, row, 'evidence_failure', 'dashboard_offers_unavailable', at,
                          offers=offers, observation=observation)
        count += added
    return count


def _publish_occurrence(db, game, dispatch_clocks):
    # The two-key namespace is distinct from the dispatch lock. Take the
    # event lock before opening a snapshot, and share it across reschedules
    # because occupied slots belong to the game. This also protects workers
    # that are still finishing after a dispatcher connection drops.
    lock = '(%s, hashtext(%s))'
    lock_args = DISPATCH_LOCK, game[0]
    if not db.execute(f'SELECT pg_try_advisory_lock{lock} AS held', lock_args).fetchone()['held']:
        return 0
    try:
        while True:
            live = False
            try:
                with db.transaction():
                    db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
                    db.execute("SET LOCAL statement_timeout='4s'")
                    db.execute('SET LOCAL jit=off')
                    at = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
                    rows = _due(db, at, game=game)
                    if not rows:
                        return 0
                    live_rows = [row for row in rows if _within_read_window(row, at)]
                    live = bool(live_rows)
                    ongoing = [row for row in live_rows if row['config']['depth_policy'] == paper_depth.LIVE_NET_POLICY
                               and not row['invalidated']]
                    legacy = [row for row in live_rows if row['config']['depth_policy'] != paper_depth.LIVE_NET_POLICY]
                    sample = _read_occurrence(db, game, legacy, at) if legacy else (None, None, None)
                    clocks = dict(dispatch_clocks, snapshot_at=at)
                    if not ongoing:
                        return _write_occurrence(db, rows, at, *sample, clocks=clocks)
                    clocks['input_read_started_at'] = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
                    live_sample = _read_occurrence(db, game, ongoing, at, observed=True)
                    clocks['input_read_finished_at'] = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
                # Open a fresh READ COMMITTED transaction for current-authority
                # validation after the sizing snapshot. Keep the per-game lock.
                if not rows[0]['schedule_id']:
                    experiment._storage_runway(db, len(rows) * 5120)
                identity = _bind_schedule(db, rows[0], at)
                if not identity:
                    return 0
                with ExitStack() as guard, db.transaction():
                    db.execute("SET LOCAL statement_timeout='4s'")
                    db.execute('SET LOCAL jit=off')
                    return _write_occurrence(db, rows, at, *sample, live_sample=live_sample,
                                             guard=guard, identity=identity, clocks=clocks)
            except SerializationFailure:
                # A concurrent writer can change the trail or schedule.
                # Discard every sampled value and recheck the live window
                # before reading again. Miss reconciliation can wait a tick.
                if not live:
                    return 0
    finally:
        db.execute(f'SELECT pg_advisory_unlock{lock}', lock_args)


def publish(db, *, connector=None, woke_at=None):
    """Dispatch due occurrences. Worker callers supply independent connections."""
    if not db.execute('SELECT pg_try_advisory_lock(%s) AS held', (DISPATCH_LOCK,)).fetchone()['held']:
        return 0
    try:
        with db.transaction():
            db.execute("SET LOCAL statement_timeout='4s'")
            at = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
            rows = _due(db, at)
            if not rows:
                return 0
            dispatch_clocks = dict(woke_at=woke_at or at,
                                   due_selected_at=db.execute('SELECT clock_timestamp() AS at').fetchone()['at'])
            # Keep the aggregate dispatch estimate, including overlapping
            # campaigns, under the existing SQL and disk runway guards.
            experiment._storage_runway(db, len(rows) * 5120)
        games = dict.fromkeys((row['source_event_id'], row['starts_at']) for row in rows)
        if connector is None or len(games) == 1:
            return sum(_publish_occurrence(db, game, dispatch_clocks) for game in games)

        def dispatch(game):
            with connector() as occurrence_db:
                return _publish_occurrence(occurrence_db, game, dispatch_clocks)

        with ThreadPoolExecutor(max_workers=OCCURRENCE_WORKERS, thread_name_prefix='paper-occurrence') as workers:
            return sum(workers.map(dispatch, games))
    finally:
        db.execute('SELECT pg_advisory_unlock(%s)', (DISPATCH_LOCK,))
