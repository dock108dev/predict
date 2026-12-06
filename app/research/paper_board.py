"""Take one committed Dashboard read per live T−10 window and freeze its picks."""

from collections import defaultdict
from datetime import timedelta
from fractions import Fraction as F

from psycopg.types.json import Jsonb

from app.comparison.execution_contract import expected
from app.comparison.experiment_depth_execution import evaluate_at_posted_profit
from app.storage.native_trading_dashboard import paper_offers
from app.storage.native_trading_values import dashboard_execution_until
from app.storage.store import encoded, hashed, stamp

from . import experiment, paper, paper_depth
from .paper_first_decisions import VISIBLE_BUDGET


READ_WINDOW = timedelta(seconds=10)
DISPATCH_LOCK = 120140
EXECUTION_RULE = 'dashboard-win-target-no-fees-1'


def _due(db, at):
    return db.execute('''SELECT t.game_id,t.schedule_id,t.target_at,t.deadline_at,
        g.source_event_id, (g.event->>'starts_at')::timestamptz AS starts_at,
        left(g.event->>'title',160) AS title,g.event->>'league' AS league,
        c.id AS campaign_id,c.payload AS config
      FROM public.ev_experiment_task t
      JOIN public.ev_experiment_game g ON (g.id,g.schedule_id)=(t.game_id,t.schedule_id)
      JOIN public.paper_campaign_day day ON day.game_date=
        ((g.event->>'starts_at')::timestamptz AT TIME ZONE 'America/New_York')::date
      JOIN public.paper_campaign c ON c.id=day.campaign_id
      CROSS JOIN public.paper_first_decision_epoch epoch
      LEFT JOIN public.paper_campaign_retirement retired ON retired.campaign_id=c.id
      WHERE t.checkpoint='late' AND g.state<>'cancelled' AND t.state<>'cancelled'
        AND epoch.singleton AND t.target_at>=epoch.board_active_at AND t.target_at<=%(at)s
        AND (t.target_at+%(window)s>=%(at)s OR t.deadline_at+%(finish)s<%(at)s)
        AND t.target_at>=(c.payload->>'prospective_start_at')::timestamptz AND c.created_at<=t.target_at
        AND c.payload->>'depth_policy'=%(policy)s AND c.payload->'leagues' ? (g.event->>'league')
        AND (retired.cutoff_at IS NULL OR t.target_at<retired.cutoff_at)
        AND NOT EXISTS (SELECT 1 FROM public.paper_campaign revision WHERE revision.payload->>'supersedes'=c.id)
        AND NOT EXISTS (SELECT 1 FROM public.paper_first_decision d
          WHERE (d.campaign_id,d.game_id,d.schedule_id,d.target_at)=(c.id,t.game_id,t.schedule_id,t.target_at))
      ORDER BY (t.target_at+%(window)s>=%(at)s) DESC,t.target_at,t.game_id,c.created_at,c.id''',
      dict(at=at, window=READ_WINDOW, finish=VISIBLE_BUDGET,
                         policy=paper_depth.NATIVE_CAMPAIGN_POLICY)).fetchall()


def _slot(family):
    return 'total' if family == 'total' else 'side'


def _occupied(db, ids):
    blocked = defaultdict(set)
    if ids:
        for row in db.execute('''SELECT d.game_id,ticket->>'family' AS family
            FROM public.paper_first_decision d CROSS JOIN LATERAL jsonb_array_elements(d.payload->'tickets') ticket
            WHERE d.game_id=ANY(%s) AND d.state='trade' ''', (list(ids),)):
            if row['family']:
                blocked[row['game_id']].add(_slot(row['family']))
            else:
                blocked[row['game_id']].update(('side', 'total'))
    return blocked


def _shortlist(rows, campaigns):
    shortlisted = defaultdict(list)
    for offer in rows:
        quote, ref = offer['quote'], offer['reference']
        if not ref or not ref.get('probability') or not quote['posted'].get('native_price_probability'):
            continue
        key = offer['game_link']['sgo_event_id'], stamp(offer['game_link']['sgo_start'])
        price = F(quote['posted']['native_price_probability'])
        if F(1, 4) <= price <= F(3, 4) and F(ref['probability']) / price - 1 >= campaigns[key]:
            shortlisted[key].append(offer)
    return shortlisted


def _ticket(row, offer, saved, at):
    revision = offer['snapshot_id']
    quote, book, reference = (saved[name] for name in ('row', 'book', 'reference'))
    limits = [row['starts_at'], stamp(quote['kickoff']), offer['reference_valid_until']]
    if execution_until := dashboard_execution_until(book):
        limits.append(execution_until)
    if lifecycle := book.get('lifecycle_valid_until'):
        limits.append(stamp(lifecycle))
    until = min(limits)
    depth = evaluate_at_posted_profit(dict(book, valid_until=until.isoformat(), reason=None), at=at,
        target=row['config']['target_profit_usd'], expected=expected(saved['record']),
        probability=reference['probability'], fees_enabled=False)
    if (not depth.get('eligible') or F(depth['modeled_net_ev']) < F(row['config']['minimum_ev'])
            or F(depth['modeled_win_profit_usd']) < F(row['config']['target_profit_usd'])):
        return None
    is_main = quote['line_role'] == 'main' or (quote['line_role'] == 'unknown'
                                             and reference.get('main_line_evidence') is True)
    return dict(id=hashed([row['campaign_id'], row['target_at'].isoformat(), revision, quote['id']]),
                frozen_quote_id=revision, game_id=row['game_id'], venue=quote['venue'], family=quote['family'],
                side=quote['side'], line=quote['line'], period=quote['period'], label=quote['selection_label'],
                posted_odds=quote['display']['posted_odds'], probability=reference['probability'],
                ev=depth['modeled_net_ev'], stake_usd=paper.money(depth['modeled_stake_usd']),
                cash_commitment_usd=depth['modeled_stake_usd'], win_profit_usd=paper.money(depth['modeled_win_profit_usd']),
                returns=dict(win=depth['modeled_win_receipt_usd'], loss='0'),
                evidence=dict(posted_probability=quote['posted']['native_price_probability'],
                              native_quantity=depth['modeled_native_quantity'],
                              book_received_at=book['received_at'],
                              posted_purchase_depth_usd=depth['at_price_liquidity']['total_purchase_usd']),
                execution_rule=EXECUTION_RULE, contract_id=quote['id'], market_id=quote['market_id'],
                portfolio_selection={'line_role': 'main' if is_main else 'alternate'},
                quote_expires_at=until.isoformat())


def _save(db, row, state, reason, at, tickets=()):
    expires = min((stamp(ticket['quote_expires_at']) for ticket in tickets), default=None)
    payload = dict(title=row['title'], league=row['league'], tickets=list(tickets),
                   source='dashboard', fees_included=False)
    return db.execute('''WITH decision AS MATERIALIZED (SELECT clock_timestamp() AS at)
      INSERT INTO public.paper_first_decision(campaign_id,game_id,schedule_id,target_at,deadline_at,
        board_read_at,decided_at,state,reason,quote_expires_at,payload)
      SELECT %(campaign_id)s,%(game_id)s,%(schedule_id)s,%(target_at)s,%(deadline_at)s,
        %(observed)s,decision.at,%(state)s,%(reason)s,%(expires)s,%(payload)s FROM decision
      WHERE (%(state)s='deadline_miss' OR decision.at<=%(deadline_at)s+%(finish)s)
      ON CONFLICT DO NOTHING''', dict(row, observed=at, state=state, reason=reason, expires=expires,
                                      payload=Jsonb(payload), finish=VISIBLE_BUDGET)).rowcount


def publish(db):
    # Take a session lock before acquiring the repeatable-read snapshot so two
    # dispatchers cannot select overlapping positions from different snapshots.
    if not db.execute('SELECT pg_try_advisory_lock(%s) AS held', (DISPATCH_LOCK,)).fetchone()['held']:
        return 0
    try:
        with db.transaction():
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
            db.execute("SET LOCAL statement_timeout='4s'")
            at = db.execute('SELECT clock_timestamp() AS at').fetchone()['at']
            rows = _due(db, at)
            if not rows:
                return 0
            live = [row for row in rows if at <= row['target_at']+READ_WINDOW]
            floors = {}
            for row in live:
                key = row['source_event_id'],row['starts_at']
                minimum = F(row['config']['minimum_ev'])
                floors[key] = min(floors.get(key, minimum), minimum)
            quotes = paper_offers(db, games=floors, at=at)
            shortlist = _shortlist(quotes, floors)
            ids = [offer['snapshot_id'] for offers in shortlist.values() for offer in offers]
            saved = {item['id']:item['payload'] for item in db.execute('''SELECT id,payload
                     FROM public.native_trading_snapshot WHERE id=ANY(%s)''', (ids,))} if ids else {}
            blocked = _occupied(db, {row['game_id'] for row in live})
            observed = {(offer['game_link']['sgo_event_id'], stamp(offer['game_link']['sgo_start']))
                        for offer in quotes}
            experiment._storage_runway(db, len(rows) * 4096)
            count = 0
            for row in rows:
                if at > row['target_at'] + READ_WINDOW:
                    count += _save(db,row,'deadline_miss','dashboard_read_window_missed',None)
                    continue
                game = row['game_id']
                key = row['source_event_id'],row['starts_at']
                candidates = []
                for offer in shortlist.get(key, ()):
                    try:
                        ticket = _ticket(row, offer, saved[offer['snapshot_id']], at)
                    except (KeyError, ValueError, ArithmeticError, TypeError):
                        continue
                    if ticket and _slot(ticket['family']) not in blocked[game]:
                        candidates.append(ticket)
                selected = paper.best_tickets(candidates,row['config']['portfolio_rule'])
                if selected:
                    for ticket in selected:
                        del ticket['portfolio_selection']
                    added = _save(db,row,'trade','qualified_dashboard_trade',at,selected)
                    if added:
                        blocked[game].update(_slot(ticket['family']) for ticket in selected)
                    count += added
                elif key in observed:
                    count += _save(db,row,'pass','no_nonconflicting_dashboard_trade',at)
                else:
                    count += _save(db,row,'evidence_failure','dashboard_offers_unavailable',at)
            return count
    finally:
        db.execute('SELECT pg_advisory_unlock(%s)', (DISPATCH_LOCK,))
