"""Read and commit each live T−10 occurrence independently."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import timedelta
from fractions import Fraction as F
from math import ceil
from sqlite3 import Error as JournalError
from time import sleep

from psycopg import DataError
from psycopg.errors import CheckViolation, LockNotAvailable, QueryCanceled, SerializationFailure
from psycopg.types.json import Jsonb

from app.storage import paper_t10_trail, pregame_clock
from app.collection.odds_http import BudgetStop
from app.collection.runtime_status import AUTHORITY_LOCK, RUNTIME_LOCK
from app.comparison.event_links import provider_key
from app.comparison.execution_contract import expected, validate_receipt
from app.comparison.experiment_depth_execution import (
    NOVIG_PRICE_BANDS, evaluate_at_posted_profit, evaluate_current_net_win, native_limit,
)
from app.comparison.native_observation import revision as book_revision, stream_witness
from app.comparison.sgo_reference import american_probability
from app.diagnostics import failure
from app.storage.native_trading import EXACT_QUOTE_LOCK, PUBLICATION_LOCK
from app.storage.native_trading_paper import current_paper_revision, paper_offers
from app.storage.native_trading_values import dashboard_execution_until, verified_main_line
from app.storage.pregame_known_withdrawals import phase_closed
from app.storage.store import hashed, stamp

from . import experiment, paper, paper_campaigns, paper_depth, records
from .paper_ledger import DECISION_GRACE, reference_math
from .paper_audit_storage import AuditCapacityExceeded


READ_WINDOW = timedelta(seconds=10)
STATUS_WINDOW = timedelta(minutes=30)
DISPATCH_LOCK = 120140
OCCURRENCE_WORKERS = 6
AUTHORITY_RETRY_SECONDS = 0.04
EXECUTION_RULE = 'dashboard-win-target-no-fees-1'
NET_EXECUTION_RULE = 'dashboard-win-target-after-fees-1'
RECHECK_CANDIDATES = 'recheck_above_floor_1'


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

# A notification can arrive on every publication. Resolve each schedule once
# and inspect the offers in the existing tie-break order. Summary active is
# maintained by native_book_summary_changed in the same offer transaction.
DISPATCH_PUBLISHED = ('''WITH dispatch_books AS MATERIALIZED (
        SELECT offer_id,sgo_event_id,sgo_start,league,active
        FROM public.native_trading_book_summary
        WHERE sgo_start>%(at)s AND sgo_start<=%(at)s+%(lead)s+%(skew)s
          AND (%(event)s::text IS NULL OR sgo_event_id=%(event)s)
    ), published AS MATERIALIZED (
        SELECT DISTINCT ON (p.sgo_event_id) p.sgo_event_id AS source_event_id,p.sgo_start AS starts_at,
            head.league,head.native_event,head.roles,e.facts AS source_event
        FROM (SELECT DISTINCT sgo_event_id,sgo_start FROM dispatch_books) p
        LEFT JOIN public.current_event e ON e.provider='sportsgameodds' AND e.native_event_id=p.sgo_event_id
        JOIN LATERAL (
            SELECT b.league,matched.native_event,matched.roles
            FROM (SELECT offer_id,league,active FROM dispatch_books
                  WHERE sgo_event_id IS NOT DISTINCT FROM p.sgo_event_id AND sgo_start=p.sgo_start
                  ORDER BY active DESC,offer_id) b
            JOIN LATERAL (
                SELECT o.record->'event' AS native_event,o.game_link->'roles' AS roles
                FROM public.native_trading_offer o
                WHERE o.id=b.offer_id AND o.starts_at>%(at)s AND o.published_at<=%(at)s
                  AND o.game_link->>'status'='matched'
                LIMIT 1
            ) matched ON true
            ORDER BY b.active DESC,b.offer_id
            LIMIT 1
        ) head ON true
        WHERE NOT COALESCE((e.scheduled_start::timestamptz<>p.sgo_start OR ('''
    + phase_closed('e') + ''')),false)
        ORDER BY p.sgo_event_id,p.sgo_start DESC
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
    novig = "c.payload->>'experiment_policy'='novig-final-ten-minutes-1'"
    window = ('d.target_at>=%(at)s-%(status_window)s' if audit else
              f'({live_net} OR d.target_at+%(window)s>=%(at)s OR d.deadline_at+%(finish)s<%(at)s)')
    pending = '' if audit else '''AND (c.cutoff_at IS NULL OR %(at)s<c.cutoff_at)
        AND NOT EXISTS (SELECT 1 FROM public.paper_first_decision decision
        WHERE (decision.campaign_id,decision.game_id)=(c.id,d.game_id)
            AND (decision.schedule_id=d.schedule_id OR decision.target_at=d.target_at
                OR (c.payload->>'experiment_policy'='novig-final-ten-minutes-1'
                    AND (decision.state='trade' OR decision.payload ? 'post_only'))))'''
    published = AUDIT_PUBLISHED if audit else DISPATCH_PUBLISHED
    # The read-only status query otherwise rebuilds every tracked occurrence
    # for each campaign. Limit once, after the earlier native kickoff is known.
    audit_scope = ('''WHERE pregame_start BETWEEN %(at)s+%(lead)s-%(status_window)s
                      AND %(at)s+%(lead)s''' if audit else '')
    event, start = game if game else (None, None)
    return db.execute(published + ''', campaigns AS MATERIALIZED (
        SELECT c.id,c.created_at,c.payload,epoch.board_active_at,retired.cutoff_at
        FROM public.paper_campaign c
        CROSS JOIN public.paper_first_decision_epoch epoch
        LEFT JOIN public.paper_campaign_retirement retired ON retired.campaign_id=c.id
        WHERE epoch.singleton AND NOT EXISTS (
            SELECT 1 FROM public.paper_campaign revision WHERE revision.payload->>'supersedes'=c.id)
    ), occurrences AS (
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
    ), due AS MATERIALIZED (
        SELECT *,pregame_start-%(lead)s AS target_at,pregame_start-%(lead)s+%(capture_window)s AS deadline_at
        FROM timed ''' + audit_scope + '''
    )
    SELECT CASE WHEN ''' + live_net + ''' THEN d.pregame_start ELSE d.deadline_at END AS decision_deadline,
        CASE WHEN ''' + live_net + ''' THEN d.pregame_start ELSE d.target_at+%(window)s END AS read_until,
        ''' + ('d.target_at,saved.*' if audit else 'd.*,c.id AS campaign_id,c.payload AS config') + '''
    FROM due d
    JOIN campaigns c ON (''' + novig + ''' OR
        (d.starts_at AT TIME ZONE 'America/New_York')::date
        BETWEEN (c.payload->>'start_date')::date AND (c.payload->>'end_date')::date)
    ''' + decision_join + '''
    WHERE (''' + novig + ''' OR d.target_at>=c.board_active_at)
        AND d.target_at<=%(at)s AND ''' + window + '''
        AND (%(start)s::timestamptz IS NULL OR d.starts_at=%(start)s)
        AND c.payload->'leagues' ? d.league
        AND (CASE WHEN ''' + novig + ''' THEN %(at)s>=(c.payload->>'activation_at')::timestamptz
            AND %(at)s<(c.payload->>'expires_at')::timestamptz
            AND (NOT (c.payload ? 'previous_experiment_id')
                OR d.target_at >= (c.payload->>'activation_at')::timestamptz)
            AND (c.cutoff_at IS NULL OR %(at)s<c.cutoff_at) ELSE true END)
        AND (CASE WHEN ''' + live_net + ''' THEN
            GREATEST(c.created_at,(c.payload->>'prospective_start_at')::timestamptz)<d.pregame_start
            AND GREATEST(c.created_at,(c.payload->>'prospective_start_at')::timestamptz)<=%(at)s
            AND (c.cutoff_at IS NULL OR LEAST(%(at)s,d.pregame_start)<=c.cutoff_at
                AND (d.pregame_start<=%(at)s OR %(at)s<c.cutoff_at))
            ELSE c.payload->>'depth_policy'=%(policy)s AND NOT d.source_only AND NOT d.invalidated
                AND d.target_at>=(c.payload->>'prospective_start_at')::timestamptz AND c.created_at<=d.target_at
                AND (c.cutoff_at IS NULL OR d.target_at<c.cutoff_at) END)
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
        JOIN public.paper_campaign c ON c.id=d.campaign_id
        WHERE d.game_id=%s AND d.state='trade' AND c.payload->>'experiment_policy'
            IS DISTINCT FROM 'novig-final-ten-minutes-1' ''', (game_id,)):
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
    if _novig_variant(row):
        config = row['config']
        activation = stamp(config['activation_at'])
        if (('previous_experiment_id' in config and row['target_at'] < activation)
                or not activation <= at < stamp(config['expires_at'])):
            return False
    if row['config'].get('depth_policy') == paper_depth.LIVE_NET_POLICY:
        return in_final_pregame_window(row['decision_deadline'], at)
    return at <= row['target_at'] + READ_WINDOW


def _novig_variant(row):
    config = row['config']
    return config.get('variant') if config.get('experiment_policy') == paper_campaigns.NOVIG_WEEK else None


def _odds_bounds(config):
    return (american_probability(str(config.get('odds_maximum', 300))),
            american_probability(str(config.get('odds_minimum', -300))))


def _ticket(row, offer, at, *, rejections=None):
    revision = offer['snapshot_id']
    quote, book, reference = (offer[name] for name in ('quote', 'book', 'reference'))
    fees = row['config'].get('depth_policy') == paper_depth.LIVE_NET_POLICY
    if _novig_variant(row) and (row['config']['venue_policy'] != paper_campaigns.NOVIG_VENUE_POLICY
                               or quote['venue'] not in row['config']['venue_policy']['allow']):
        return None
    strict_win = _novig_variant(row) == 'win_25'
    authority = offer.get('quote_authority') if strict_win else None
    if strict_win and (not authority or not authority['eligible']):
        if rejections is not None:
            rejections[(authority or {}).get('reason') or 'execution_quote_unverified'] += 1
        return None
    is_main = offer['line_role'] == 'main' if strict_win else verified_main_line(quote['line_role'], reference)
    if fees and (not is_main or quote['period'] != 'full_game'
                 or quote['family'] not in ('moneyline', 'spread', 'total')):
        if rejections is not None:
            rejections['unverified_main_line'] += 1
        return None
    limits = [row['starts_at'], stamp(quote['kickoff'])]
    if strict_win:
        limits.extend((authority['book_valid_until'], authority['reference_valid_until']))
    elif fees:
        if lifecycle := offer.get('lifecycle_until') or book.get('lifecycle_valid_until'):
            limits.append(stamp(lifecycle))
    else:
        limits.append(offer['reference_valid_until'])
        if execution_until := dashboard_execution_until(book):
            limits.append(execution_until)
        if lifecycle := book.get('lifecycle_valid_until'):
            limits.append(stamp(lifecycle))
    until = min(limits)
    if _novig_variant(row) == 'post_only':
        return _post_only_intent(row, offer, at, until, rejections)
    sizing = dict(at=at, target=row['config']['target_profit_usd'],
                  expected=expected(offer['record']), probability=reference['probability'])
    if strict_win:
        depth = evaluate_current_net_win(book, book_valid_until=authority['book_valid_until'], **sizing)
    else:
        depth = evaluate_at_posted_profit(dict(book, valid_until=until.isoformat(), reason=None),
                                         fees_enabled=fees, **sizing)
    if (not depth.get('eligible') or F(depth['modeled_net_ev']) < F(row['config']['minimum_ev'])
            or F(depth['modeled_win_profit_usd']) < F(row['config']['target_profit_usd'])):
        if rejections is not None:
            reason = depth.get('reason')
            rejection = ('insufficient_size' if reason in ('insufficient_displayed_size', 'confirmed_empty', 'truncated')
                         else 'fees_or_terms_unverified' if reason else 'ev_below_minimum')
            rejections[rejection] += 1
        return None
    odds_min, odds_max = _odds_bounds(row['config']) if strict_win else (F(1, 4), F(3, 4))
    if fees and (F(depth['modeled_net_ev']) == F(row['config']['minimum_ev'])
                 or not odds_min <= F(depth['limit_price']) <= odds_max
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
                              available_native_quantity=depth['available_native_quantity'],
                              posted_purchase_depth_usd=depth['at_price_liquidity']['total_purchase_usd']),
                execution_rule=EXECUTION_RULE, contract_id=quote['id'], market_id=quote['market_id'],
                portfolio_selection={'line_role': 'main' if is_main else 'alternate'},
                quote_expires_at=until.isoformat())
    if fees:
        ticket.update(execution_rule=NET_EXECUTION_RULE, fee_usd=depth['modeled_fee_usd'],
                      fee_is_upper_bound=depth['fee_is_upper_bound'],
                      fee_model=book['fee'].get('model'))
        ticket['returns']['loss'] = str(F(depth['modeled_stake_usd']) + F(depth['modeled_loss_usd']))
        ticket['evidence'].update(quote_deadline_basis='book_and_reference' if strict_win else 'pregame_lifecycle',
                                  receipt_valid_until=book.get('valid_until'), book_revision=book_revision(book))
    if strict_win:
        ticket['evidence'].update(
            sizing_basis='net_win', target_net_win_usd=str(row['config']['target_profit_usd']),
            approved_limit_price=depth['limit_price'],
            effective_price=str(F(depth['modeled_stake_usd']) / F(depth['modeled_win_receipt_usd'])),
            book_valid_until=authority['book_valid_until'].isoformat(),
            reference_valid_until=authority['reference_valid_until'].isoformat(),
        )
    return ticket


def _post_only_intent(row, offer, at, until, rejections):
    quote, book, reference = (offer[name] for name in ('quote', 'book', 'reference'))
    # The same native book image must prove both sides of the spread. An old
    # catalog bid cannot be paired with the ask of a newer detailed image.
    bid_wire = book.get('selected_best_bid_probability')
    if bid_wire is None:
        rejections['post_only_bid_unavailable'] += 1
        return None
    validate_receipt(dict(book, valid_until=until.isoformat(), reason=None), at, expected(offer['record']))
    bid, ask = F(bid_wire), F(quote['posted']['native_price_probability'])
    probability = F(reference['probability'])
    ceiling = min(ask, F(3, 4), probability / (1 + F(row['config']['minimum_ev'])))
    limit = native_limit(ceiling, NOVIG_PRICE_BANDS)
    if limit == ask or limit == probability / (1 + F(row['config']['minimum_ev'])):
        limit = native_limit(limit - F(1, 1000), NOVIG_PRICE_BANDS)
    if not (F(1, 4) <= limit <= F(3, 4) and bid < limit < ask):
        rejections['post_only_no_qualifying_inside_price'] += 1
        return None
    # Novig charges the taker. Assume zero maker credits and retain the
    # intended size separately from filled quantity (which is unobserved).
    payout = F(book['payout_usd'])
    if payout != F(1, 100) or F(book['quantity_increment']) != 1:
        rejections['post_only_quantity_grid_unverified'] += 1
        return None
    quantity = ceil(F(row['config']['target_profit_usd']) / ((1 - limit) * payout))
    expires = min(until, stamp(row['config']['expires_at']), row['decision_deadline'])
    revision = offer['snapshot_id']
    return dict(id=hashed([row['campaign_id'], row['target_at'].isoformat(), revision, quote['id']]),
                frozen_quote_id=revision, game_id=row['game_id'], venue='novig', family=quote['family'],
                side=quote['side'], line=quote['line'], period=quote['period'], label=quote['selection_label'],
                reference_math=reference_math(reference), probability=reference['probability'],
                ev=str(probability / limit - 1), fee_usd='0', limit_price=str(limit),
                intended_cash_usd=str(quantity * payout * limit),
                execution_rule='novig-post-only-1', contract_id=quote['id'], market_id=quote['market_id'],
                fill_state='unknown', filled_native_quantity=None, queue_state='unknown',
                fill_evidence='no_retained_post_intent_queue_and_matching_trade_proof',
                book_bid=str(bid), book_ask=str(ask), quote_expires_at=expires.isoformat(),
                evidence=dict(posted_probability=str(ask), native_quantity=str(quantity),
                              book_received_at=book['received_at'], book_revision=book_revision(book),
                              available_native_quantity=book['levels'][0]['quantity']))


def _save(db, row, state, reason, at, tickets=(), offers=None, *, sizing_errors=0, observation=None,
          winning_offer=None, post_only=None, candidate_plan=None):
    # Only this named record-capacity failure is safe to contain. A savepoint
    # rolls back the decision, required audit and any Paper handoff together.
    try:
        with db.transaction():
            return _save_required(db, row, state, reason, at, tickets, offers,
                                  sizing_errors=sizing_errors, observation=observation,
                                  winning_offer=winning_offer, post_only=post_only,
                                  candidate_plan=candidate_plan)
    except (CheckViolation, AuditCapacityExceeded) as error:
        constraint = (error.diag.constraint_name if isinstance(error, CheckViolation)
                      else 'paper_price_audit_evidence_capacity')
        if constraint not in ('paper_price_audit_decision_payload_check', 'paper_price_audit_evidence_capacity') or not winning_offer:
            raise
        revision = winning_offer['snapshot_id']
        rejection = 'decision_audit_capacity_exceeded'
        book = winning_offer['book']
        disposition = dict(version='paper-audit-disposition-1', reason=rejection,
                           constraint=constraint, sqlstate=getattr(error, 'sqlstate', None),
                           offer_id=winning_offer['offer_id'], offer_revision=revision,
                           source_event_id=row['source_event_id'], source_start_at=row['starts_at'].isoformat(),
                           observed_at=at.isoformat(), sequence=book.get('sequence'))
        db.execute('''INSERT INTO public.paper_audit_disposition
            (campaign_id,game_id,schedule_id,target_at,offer_revision,reason,payload)
            VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
            (row['campaign_id'],row['game_id'],row['schedule_id'],row['target_at'],revision,
             rejection,Jsonb(disposition)))
        _record_assessment(db, row, {}, None, 0, {rejection: 1}, {rejection: revision},
                           state='rejected', selected=winning_offer, authority=rejection)
        return 0


def _save_required(db, row, state, reason, at, tickets=(), offers=None, *, sizing_errors=0, observation=None,
                   winning_offer=None, post_only=None, candidate_plan=None):
    variant = _novig_variant(row)
    if variant and winning_offer:
        book = winning_offer['book']
        native_start = stamp(book['contract']['starts_at'])
        # A verified alias correction can move an offer to another SGO
        # source ID. The frozen native event and start still occupy this
        # campaign's prospective decision.
        with db.transaction():
            db.execute('SELECT pg_advisory_xact_lock(%s,hashtext(%s))',
                       (DISPATCH_LOCK, book['event_id']))
            prior = db.execute("""SELECT 1 FROM public.paper_price_audit_decision
                WHERE campaign_id=%s AND payload#>>'{market,event_id}'=%s
                  AND (payload#>>'{market,native_start_at}')::timestamptz=%s LIMIT 1""",
                (row['campaign_id'], book['event_id'], native_start)).fetchone()
            if prior:
                return 0
    if variant == 'win_25' and state == 'trade' and winning_offer and tickets:
        from . import novig_paper_automation
        automate = row['campaign_id'] == novig_paper_automation.CAMPAIGN or candidate_plan is not None
        if candidate_plan is not None:
            novig_paper_automation.activation_lock(db, shared=True, campaign_id=row['campaign_id'])
        elif automate:
            novig_paper_automation.activation_lock(db, shared=True)
    else:
        automate = False
    expires = min((stamp(ticket['quote_expires_at']) for ticket in tickets), default=None)
    if post_only:
        expires = stamp(post_only['quote_expires_at'])
    fees = row['config'].get('depth_policy') == paper_depth.LIVE_NET_POLICY
    deadline = row.get('decision_deadline', row['deadline_at'])
    payload = dict(title=row['title'], league=row['league'], tickets=list(tickets),
                   source='dashboard', fees_included=fees)
    if variant:
        payload.update(experiment_policy=paper_campaigns.NOVIG_WEEK, variant=variant)
    if post_only:
        payload['post_only'] = post_only
    if fees:
        payload['decision_policy'] = paper_depth.LIVE_NET_POLICY
        if tickets:
            payload['quote_deadline_basis'] = tickets[0]['evidence']['quote_deadline_basis']
        evidence = (paper_t10_trail.window_evidence(db, row) or {}).get('window_evidence') or {}
        # The complete assessment freezes in its own row with this decision.
        # Keep the decision's separately bounded payload available for the ticket.
        if tickets or post_only:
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
            chosen = [winning_offer] if winning_offer else [offer for offer in offers.candidates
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
        %(observed)s,decision.at,%(state)s,%(reason)s,
        CASE WHEN %(state)s='trade' THEN %(expires)s::timestamptz END,%(payload)s FROM decision
      WHERE (%(week_expires)s::timestamptz IS NULL OR decision.at<%(week_expires)s)
        AND NOT EXISTS (SELECT 1 FROM public.paper_campaign_retirement r
                 WHERE r.campaign_id=%(campaign_id)s AND r.cutoff_at<=decision.at)
        AND CASE WHEN %(fees)s THEN
          CASE WHEN %(observed)s::timestamptz IS NULL THEN decision.at>=%(deadline_at)s
               ELSE decision.at<%(deadline_at)s AND COALESCE(decision.at<%(expires)s,true) END
        ELSE %(state)s='deadline_miss' OR decision.at<=%(deadline_at)s+%(finish)s END
      ON CONFLICT DO NOTHING RETURNING decided_at''', dict(
        row, observed=at, state=state, reason=reason, expires=expires, fees=fees, deadline_at=deadline,
        payload=Jsonb(payload), finish=DECISION_GRACE, week_expires=row['config'].get('expires_at'))).fetchone()
    if saved:
        if state == 'trade' and tickets:
            from . import result_scope

            result_scope.schedule(db, row['game_id'], at=saved['decided_at'])
        paper_t10_trail.record_decision(db, row, decided_at=saved['decided_at'], at=at,
                                       state=state, reason=reason, observation=observation)
        if _novig_variant(row) and winning_offer and (tickets or post_only):
            from .paper_price_audit import freeze_decision
            freeze_decision(db, row, post_only or tickets[0], winning_offer,
                            observed_at=at, decided_at=saved['decided_at'], candidate_plan=candidate_plan)
            if automate:
                novig_paper_automation.enqueue(db, row, tickets[0], winning_offer, decided_at=saved['decided_at'])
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
            authority = offer.get('quote_authority') if offer.get('requires_execution_authority') else None
            expired = (execution_until and execution_until <= at and
                       (authority is not None or not offer.get('observed')))
            observation = dict(offer_id=quote['id'], revision=offer['snapshot_id'],
                               venue=quote['venue'], family=quote['family'], selection_label=quote['selection_label'],
                               line=quote['line'], posted_odds=price, received_at=received,
                               market_id=book.get('market_id'), offer_published_at=offer['published_at'].isoformat(),
                               request_started_at=started, http_status=status, valid_until=valid,
                               confirmation_until=valid,
                               confirmation_state='expired' if expired else 'current',
                               reason=(authority or {}).get('reason') or quote.get('eligibility_reason')
                               or quote['liquidity'].get('reason'))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        observed.append((received_at, observation))
    return max(observed, key=lambda item: item[0], default=(None, None))[1]


def _read_occurrence(db, game, rows, at, *, observed=False, venue=None, post_only=False,
                     require_execution_authority=False):
    minimum = min(F(row['config']['minimum_ev']) for row in rows)
    try:
        # A canceled statement invalidates its savepoint, leaving the
        # occurrence transaction available to record the failed read.
        with db.transaction():
            options = {'observed': True} if observed else {}
            if venue:
                options.update(venue=venue, post_only=post_only)
            if require_execution_authority:
                lower, upper = _odds_bounds(rows[0]['config'])
                options.update(require_execution_authority=True, odds_min=lower, odds_max=upper)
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


def _lock_novig_inputs(db, source_event_id, book, reference, *, confirmations=None, row_locks=True):
    """Fence exact quote and reference inputs through decision or signed send."""
    from app.storage.native_trading import EXACT_MARKET_LOCK
    from app.storage.native_trading_sgo_publication import REFERENCE_EVENT_LOCK

    for namespace, key, owner in (
        (EXACT_MARKET_LOCK, book['event_id']+'|'+book['market_id'], 'exact_market_writer'),
        (REFERENCE_EVENT_LOCK, source_event_id, 'exact_reference_writer'),
    ):
        if not db.execute('SELECT pg_try_advisory_xact_lock_shared(%s,hashtext(%s)) AS held',
                          (namespace,key)).fetchone()['held']:
            raise QuoteAuthorityBusy(owner)
    if reference is None:
        return True
    prices = reference.get('required_input_prices') or reference.get('qualifying_prices') or reference.get('prices') or ()
    ids = sorted({price['input_id'] for price in prices if price.get('input_id')})
    if not ids:
        return False
    fence = ' FOR SHARE NOWAIT' if row_locks else ''
    try:
        db.execute('''SELECT native_event_id FROM public.current_event
            WHERE provider='sportsgameodds' AND native_event_id=%s'''+fence, (source_event_id,))
        # The collector may lock the backing row, while the compatibility
        # view is read-only. Keep the same frame and the existing role grants.
        db.execute('''SELECT event_id FROM public.sgo_event_evidence
            WHERE kind='frame' AND event_id=%s'''+fence, (source_event_id,))
        quotes = db.execute('''SELECT id,revision,is_current FROM public.sgo_quote_revision
            WHERE id=ANY(%s) AND is_current ORDER BY id'''+fence, (ids,)).fetchall()
        db.execute('''SELECT quote_id FROM public.sgo_line_presence
            WHERE quote_id=ANY(%s) ORDER BY quote_id'''+fence, (ids,))
    except LockNotAvailable as error:
        raise QuoteAuthorityBusy('exact_reference_input_writer') from error
    if len(quotes) != len(ids) or not all(quote['is_current'] for quote in quotes):
        return False
    if confirmations is not None:
        sampled = {item['input_id']:item['input_revision'] for item in confirmations}
        return all(sampled.get(quote['id']) == quote['revision'] for quote in quotes)
    return True


def _lock_current_quote(db, row, offer, *, lock_aliases=False):
    # Keep unrelated venue publications out of the decision's critical path.
    # Freeze new links for journal aliases and this game's clock through commit.
    stream = stream_witness(offer['book'])
    novig = offer['book']['venue'] == 'novig'
    locks = [] if novig else [(records.CURRENT_LOCK, 'current_input_writer')]
    if lock_aliases:
        # The journal checks every linked venue alias for this occurrence.
        # Both native publication lanes can change that alias set.
        locks[:0] = [(PUBLICATION_LOCK, 'native_publication_writer'),
                     (EXACT_QUOTE_LOCK, 'exact_quote_writer')]
    if stream:
        locks.extend(((AUTHORITY_LOCK, 'runtime_authority_writer'), (RUNTIME_LOCK + 1, 'stream_authority_writer')))
    with db.transaction():
        for lock, owner in locks:
            if not db.execute('SELECT pg_try_advisory_xact_lock_shared(%s) AS held', (lock,)).fetchone()['held']:
                raise QuoteAuthorityBusy(owner)
        if novig and not _lock_novig_inputs(db, row['source_event_id'], offer['book'], offer['reference'],
                                          confirmations=offer.get('reference_confirmations')):
            return False
        if not db.execute('SELECT pg_try_advisory_xact_lock_shared(%s,hashtext(%s)) AS held',
                          (pregame_clock.CLOCK_LOCK, row['source_event_id'])).fetchone()['held']:
            raise QuoteAuthorityBusy('pregame_clock_writer')
        try:
            db.execute('SELECT id FROM public.native_trading_offer WHERE id=%s FOR SHARE NOWAIT', (offer['offer_id'],))
        except LockNotAvailable as exc:
            raise QuoteAuthorityBusy('exact_offer_writer') from exc
        if stream or offer['book']['venue'] == 'novig':
            runtime = db.execute('''SELECT dispatch,global_stopped,paused_sources
                FROM public.data_runtime WHERE singleton FOR SHARE''').fetchone()
            if offer.get('requires_execution_authority') and (
                    not runtime or not runtime['dispatch'] or runtime['global_stopped']
                    or 'novig' in runtime['paused_sources']):
                return False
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
                       state='observed', selected=None, authority=None, recheck=None):
    assessment = dict(state=state)
    if offers is not None:
        assessment.update(matched=offers.offers, with_reference=offers.usable, main=offers.verified_main,
                          qualified=qualified, example={'revision': offers.example['revision']} if offers.example else None)
        if offers.current_production is not None:
            assessment['current_production_count'] = offers.current_production['count']
    if recheck is not None:
        assessment['recheck'] = recheck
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
    paper_t10_trail.record_window_evidence(db, row, assessment, reasons, clocks=clocks,
                                         current_production=offers.current_production if offers else None)


def _recheck_win25(db, row, at, offers, candidates, rejections, examples, clocks, sizing_errors):
    by_revision = {(offer['snapshot_id'], offer['quote']['id']): offer for offer in offers.candidates}
    attempts = []
    current = []
    for ordinal, ticket in enumerate(sorted(candidates, key=paper.best_order), 1):
        offer = by_revision[ticket['frozen_quote_id'], ticket['contract_id']]
        checked_at = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
        expires = stamp(ticket['quote_expires_at'])
        fact = dict(ordinal=ordinal, ticket_id=ticket['id'], offer_id=offer['offer_id'],
                    offer_revision=offer['snapshot_id'], selection=ticket['label'],
                    modeled_ev=ticket['ev'], checked_at=checked_at.isoformat(),
                    quote_expires_at=ticket['quote_expires_at'])
        if not _within_read_window(row, checked_at):
            rejected, authority = 'decision_window_closed', 'decision_window_closed'
        elif checked_at >= expires:
            rejected, authority = 'offer_expired_before_recheck', 'offer_expired_before_recheck'
        else:
            # A busy candidate must allow the other fresh selections a turn.
            rejected, authority = _confirm_current_quote(db, row, offer, lock_aliases=False,
                                                         retry=len(candidates) == 1)
        fact.update(reason=rejected, authority=authority)
        attempts.append(fact)
        if rejected:
            rejections[rejected] += 1
            examples[rejected] = offer['snapshot_id']
        else:
            current.append((fact, ticket, offer, expires))

    # All contenders have been rechecked against the current rows, with the
    # accepted inputs locked until the decision and its one Paper work commit.
    # Recheck the clocks again because earlier contenders may have expired.
    for index, (fact, ticket, offer, expires) in enumerate(current):
        now = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
        if expires > now and _within_read_window(row, now):
            remaining = current[index+1:]
            _record_assessment(db, row, dict(clocks, assessed_at=now), offers, len(candidates), rejections, examples,
                               selected=offer, authority='current',
                               recheck=dict(current=1+sum(item[3] > now for item in remaining),
                                            selected_ordinal=fact['ordinal']))
            plan = dict(primary_ordinal=fact['ordinal'], production_attempts=attempts,
                        alternates=[(other['ordinal'], alt, proof) for other, alt, proof, _ in remaining])
            frozen = {key: value for key, value in ticket.items() if key != 'portfolio_selection'}
            saved = _save(db, row, 'trade', 'qualified_dashboard_trade', at, [frozen], offers,
                          sizing_errors=sizing_errors, winning_offer=offer, candidate_plan=plan)
            if saved:
                return saved
            now = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
            if now < expires:
                return 0
        reason = 'offer_expired_before_freeze' if expires <= now else 'decision_window_closed'
        fact.update(reason=reason, authority=reason)
        rejections[reason] += 1
        examples[reason] = offer['snapshot_id']

    assessed_at = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
    _record_assessment(db, row, dict(clocks, assessed_at=assessed_at), offers, len(candidates), rejections, examples,
                       recheck=dict(current=0))
    return 0


def _write_occurrence(db, rows, at, offers, observation, read_error, *,
                      live_sample=None, novig_sample=None, novig_win_sample=None, guard=None, identity=None, clocks):
    # Refresh the capacity check after evidence reads, immediately before the
    # occurrence can add schedule, decision, or trail records.
    experiment._storage_runway(db, len(rows) * 5120)
    identity = identity or _bind_schedule(db, rows[0], at)
    if not identity:
        return 0
    game_id, schedule_id = identity
    live = any(_within_read_window(row, at) for row in rows)
    legacy_blocked = _occupied(db, game_id) if live and any(not _novig_variant(row) for row in rows) else set()
    legacy_sample = offers, observation, read_error
    journal = None
    count = 0
    for row in rows:
        row = dict(row, game_id=game_id, schedule_id=schedule_id)
        fees = row['config'].get('depth_policy') == paper_depth.LIVE_NET_POLICY
        variant = _novig_variant(row)
        blocked = set() if variant else legacy_blocked
        if variant == 'win_25' and novig_win_sample is not None:
            offers, observation, read_error = novig_win_sample
        elif variant and novig_sample is not None:
            offers, observation, read_error = novig_sample
        else:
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
            if variant == 'win_25' and row['config'].get('candidate_policy') == RECHECK_CANDIDATES:
                count += _recheck_win25(db, row, at, offers, candidates, rejections, examples, assessed, sizing_errors)
                continue
            selected = [min(candidates, key=paper.best_order)]
            winning_offer = next(offer for offer in offers.candidates
                                 if offer['snapshot_id'] == selected[0]['frozen_quote_id']
                                 and offer['quote']['id'] == selected[0]['contract_id'])
            if variant:
                rejected, authority = _confirm_current_quote(db, row, winning_offer, lock_aliases=False)
                if rejected:
                    rejections[rejected] += 1
                    examples[rejected] = winning_offer['snapshot_id']
                _record_assessment(db, row, assessed, offers, len(candidates), rejections, examples,
                                   selected=winning_offer, authority=authority)
                if not rejected:
                    if variant == 'post_only':
                        count += _save(db, row, 'pass', 'post_only_intent_recorded', at, offers=offers,
                                       winning_offer=winning_offer, post_only=selected[0])
                    else:
                        del selected[0]['portfolio_selection']
                        count += _save(db, row, 'trade', 'qualified_dashboard_trade', at, selected, offers,
                                       sizing_errors=sizing_errors, winning_offer=winning_offer)
                continue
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
                    novig = [row for row in ongoing if _novig_variant(row) in ('win_5', 'post_only')]
                    novig_win = [row for row in ongoing if _novig_variant(row) == 'win_25']
                    ordinary = [row for row in ongoing if not _novig_variant(row)]
                    legacy = [row for row in live_rows if row['config']['depth_policy'] != paper_depth.LIVE_NET_POLICY]
                    sample = _read_occurrence(db, game, legacy, at) if legacy else (None, None, None)
                    clocks = dict(dispatch_clocks, snapshot_at=at)
                    if not ongoing:
                        return _write_occurrence(db, rows, at, *sample, clocks=clocks)
                    clocks['input_read_started_at'] = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
                    live_sample = _read_occurrence(db, game, ordinary, at, observed=True) if ordinary else None
                    novig_sample = (_read_occurrence(db, game, novig, at, observed=True, venue='novig',
                        post_only=any(_novig_variant(row) == 'post_only' for row in novig)) if novig else None)
                    novig_win_sample = (_read_occurrence(db, game, novig_win, at, observed=True, venue='novig',
                        require_execution_authority=True) if novig_win else None)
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
                                             novig_sample=novig_sample, novig_win_sample=novig_win_sample,
                                             guard=guard, identity=identity, clocks=clocks)
            except SerializationFailure:
                # A concurrent writer can change the trail or schedule.
                # Discard every sampled value and recheck the live window
                # before reading again. Miss reconciliation can wait a tick.
                if not live:
                    return 0
    finally:
        db.execute(f'SELECT pg_advisory_unlock{lock}', lock_args)


def _acknowledge_novig_week(db, at, rows):
    campaign = db.execute('''SELECT c.id,c.payload,retired.cutoff_at,ack.checked_at,ack.due_games
        FROM public.paper_campaign c
        LEFT JOIN public.paper_campaign_retirement retired ON retired.campaign_id=c.id
        LEFT JOIN public.paper_novig_week_collector ack ON ack.campaign_id=c.id
        WHERE c.payload->>'experiment_policy'='novig-final-ten-minutes-1' AND c.payload->>'variant'='win_25'
          AND %s >= (c.payload->>'activation_at')::timestamptz AND %s < (c.payload->>'expires_at')::timestamptz
          AND (retired.cutoff_at IS NULL OR %s < retired.cutoff_at)''', (at, at, at)).fetchone()
    if not campaign:
        return
    due = len({(row['source_event_id'], row['starts_at']) for row in rows if
               (row['campaign_id'] == campaign['id'] or 'previous_experiment_id' not in campaign['payload'])
               and _novig_variant(row) and not row['invalidated'] and _within_read_window(row, at)})
    if campaign['checked_at'] and due == campaign['due_games'] and at - campaign['checked_at'] < timedelta(seconds=15):
        return
    config = campaign['payload']
    until = min(stamp(config['expires_at']), campaign['cutoff_at'] or stamp(config['expires_at']))
    future = db.execute('''WITH slate AS (
        SELECT COALESCE(clock.starts_at,e.scheduled_start::timestamptz)-interval '10 minutes' AS opens_at
        FROM public.current_event e LEFT JOIN public.pregame_clock clock
            ON (clock.source_event_id,clock.source_starts_at)=(e.native_event_id,e.scheduled_start::timestamptz)
        WHERE e.provider='sportsgameodds' AND e.competition=ANY(%s)
          AND e.scheduled_start::timestamptz>%s
          AND e.facts->>'home' IS NOT NULL AND e.facts->>'away' IS NOT NULL
          AND NOT COALESCE(''' + phase_closed('e') + ''',false)
    ) SELECT min(opens_at) AS opens_at FROM slate WHERE opens_at>%s AND opens_at<%s''',
        (config['leagues'], at, at, until)).fetchone()['opens_at']
    db.execute('''INSERT INTO public.paper_novig_week_collector (campaign_id,checked_at,due_games,next_window_at)
        VALUES (%s,%s,%s,%s) ON CONFLICT (campaign_id) DO UPDATE SET checked_at=EXCLUDED.checked_at,
            due_games=EXCLUDED.due_games,next_window_at=EXCLUDED.next_window_at''', (campaign['id'], at, due, future))


def publish(db, *, connector=None, woke_at=None):
    """Dispatch due occurrences. Worker callers supply independent connections."""
    if not db.execute('SELECT pg_try_advisory_lock(%s) AS held', (DISPATCH_LOCK,)).fetchone()['held']:
        return 0
    try:
        with db.transaction():
            db.execute("SET LOCAL statement_timeout='4s'")
            at = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
            rows = _due(db, at)
            _acknowledge_novig_week(db, at, rows)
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
