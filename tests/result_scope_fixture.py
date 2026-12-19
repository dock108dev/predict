"""Authored durable trade evidence for disposable result-scope tests."""
from datetime import timedelta

from psycopg.types.json import Jsonb

from app.research import paper_board, paper_campaigns, result_scope
from app.storage.store import encoded, hashed, stamp
from tests.test_paper_campaigns import native_fixed_config


def durable_trade(db, game_id, *, campaign='result-scope-fixture', ticket_id=None):
    game = db.execute('SELECT * FROM public.ev_experiment_game WHERE id=%s', (game_id,)).fetchone()
    start = stamp(game['event']['starts_at'])
    target = start - timedelta(minutes=10)
    day = paper_campaigns._target_day(target).isoformat()
    body = native_fixed_config(start_date=day, end_date=day, prospective_start_at=target.isoformat())
    body['name'] = campaign
    config = dict(paper_campaigns.configuration(body), discoverable=True)
    identity = hashed(config)
    db.execute('''INSERT INTO public.paper_campaign(id,payload,payload_bytes) VALUES(%s,%s,%s)
        ON CONFLICT DO NOTHING''', (identity, Jsonb(config), len(encoded(config))))
    ticket = dict(id=ticket_id or hashed([campaign, game_id, game['schedule_id']]), game_id=game_id,
                  venue='novig', family='moneyline', side='home', line=None, period='full_game',
                  execution_rule=paper_board.EXECUTION_RULE, cash_commitment_usd='10',
                  ev='1/10', returns=dict(win='20', loss='0'))
    payload = dict(title=game['event'].get('title', 'Away at Home'), league=game['event']['league'],
                   tickets=[ticket], source='dashboard')
    db.execute('''INSERT INTO public.paper_first_decision
        (campaign_id,game_id,schedule_id,target_at,deadline_at,board_read_at,decided_at,
         state,reason,quote_expires_at,payload)
        VALUES(%s,%s,%s,%s,%s,%s,%s,'trade','authored_result_scope_fixture',%s,%s)''',
        (identity, game_id, game['schedule_id'], target, start, target, target + timedelta(seconds=1),
         start, Jsonb(payload)))
    result_scope.schedule(db, game_id, at=target + timedelta(seconds=1))
    return dict(campaign_id=identity, game_id=game_id, schedule_id=game['schedule_id'], ticket=ticket)
