"""Author synthetic prior policies only for tests of retained evidence and recovery."""
import os
from datetime import date, datetime, time, timedelta, timezone

from psycopg.types.json import Jsonb

from app.research import execution_framework as execution, paper, paper_depth, records, workspace
from app.research import paper_campaigns
from app.research.paper_campaigns import (
    ALL_SPORTS, EASTERN, NOVIG_WEEK_NAME, NOVIG_WEEK, NOVIG_VENUE_POLICY, NOVIG_VARIANTS,
    configuration, registration, insert_registration, novig_week_status,
    novig_week_archived, _novig_week_configs,
)
from app.research.novig_paper_automation import (
    _campaign, activation_lock, lock_active_control, control, PAPER_ENVIRONMENT,
)
from app.storage.store import stamp, hashed


def disposable(db):
    if db.info.host != os.environ.get("DA_TEST_PGSOCKET") or not db.info.host.startswith("/tmp/predict-pg-"):
        raise ValueError("Disposable PostgreSQL required")


def create_live(db, body):
    disposable(db)
    if (not isinstance(body, dict) or set(body) - {'name', 'start_date', 'end_date', 'supersedes', 'fees_included'}
            or not isinstance(body.get('fees_included', False), bool)):
        raise workspace.SelectionError('Enter a name and dates for the live experiment.')
    start = date.fromisoformat(workspace.game_day(body.get('start_date')))
    now = db.execute('SELECT clock_timestamp() now').fetchone()['now']
    if start < now.astimezone(EASTERN).date():
        raise workspace.SelectionError('Choose today or a future start date.')
    start_of_window = datetime.combine(start, time.min, EASTERN) - timedelta(minutes=10)
    fields = dict(body)
    live_net = fields.pop('fees_included', False)
    minimum = '3/100' if live_net else '1/25'
    policy = dict(fields, scope=ALL_SPORTS, portfolios=['best_venue'], sizing_mode='fixed_profit',
                  target_profit_usd='25', kelly_comparison=False, minimum_ev=minimum,
                  bucket_edges=[minimum, '2/25', '3/20', '1/4'],
                  portfolio_rule=paper.MAIN_FIRST_ONE_PER_GAME if live_net else paper.MAIN_FIRST_SIDE_AND_TOTAL,
                  depth_policy=paper_depth.LIVE_NET_POLICY if live_net else paper_depth.NATIVE_CAMPAIGN_POLICY,
                  prospective_start_at=max(now, start_of_window).isoformat(timespec='seconds'))
    with db.transaction():
        records._writer_lock(db)
        identity, config, exists = registration(db, policy)
        if not exists:
            insert_registration(db, identity, config)
    return dict(id=identity, **config)


def activate_novig_week(db):
    """Register the production-book paper week exactly once, at the database clock."""
    disposable(db)
    with db.transaction():
        records._writer_lock(db)
        if not _novig_week_configs(db):
            if novig_week_archived(db):
                raise workspace.UnknownSelection('This paper week was archived.')
            opened = db.execute('SELECT clock_timestamp() AS now').fetchone()['now'].astimezone(timezone.utc)
            expires = opened + timedelta(hours=168)
            template = configuration(dict(
                name=NOVIG_WEEK_NAME, start_date=opened.astimezone(EASTERN).date().isoformat(),
                end_date=expires.astimezone(EASTERN).date().isoformat(),
                prospective_start_at=opened.isoformat(), scope=ALL_SPORTS, portfolios=['best_venue'],
                sizing_mode='fixed_profit', target_profit_usd='25', kelly_comparison=False,
                minimum_ev='3/100', bucket_edges=['3/100', '2/25', '3/20', '1/4'],
                portfolio_rule=paper.MAIN_FIRST_ONE_PER_GAME, depth_policy=paper_depth.LIVE_NET_POLICY,
            ))
            template.update(experiment_policy=NOVIG_WEEK, activation_at=opened.isoformat(),
                            expires_at=expires.isoformat(), venue_policy=NOVIG_VENUE_POLICY,
                            market_families=['moneyline', 'spread', 'total'], pregame_window_seconds=600,
                            occupancy_policy='isolated-variant-per-game-1',
                            odds_minimum=-300, odds_maximum=300,
                            minimum_ev_comparison='strictly_above', book_environment='production_public')
            parent = None
            for variant, name, target in NOVIG_VARIANTS:
                config = dict(template, variant=variant, target_profit_usd=target,
                              discoverable=parent is None)
                if parent:
                    config.update(name=f'{NOVIG_WEEK_NAME} · {name}', parent_experiment_id=parent)
                identity = paper_campaigns.hashed(config)
                insert_registration(db, identity, config, created_at=opened)
                parent = parent or identity
            _notify_novig_week(db)
        return novig_week_status(db)


def _notify_novig_week(db):
    from app.storage.paper_t10_trail import UPDATES_CHANNEL

    db.execute('SELECT pg_notify(%s,%s)', (UPDATES_CHANNEL, 'novig_week_activated'))


def restart_novig_week(db, expected_id):
    """Open the next prospective run without rewriting the prior run or its results."""
    disposable(db)
    from app.research import paper_board, novig_paper_automation

    with db.transaction():
        # Finish any collector dispatch that already read the old campaign.
        db.execute('SELECT pg_advisory_xact_lock(%s)', (paper_board.DISPATCH_LOCK,))
        novig_paper_automation.lock_active_control(db)
        records._writer_lock(db)
        configs = _novig_week_configs(db)
        baseline = configs.get('win_25')
        if not baseline:
            raise workspace.UnknownSelection('Start the Novig paper week before creating a fresh run.')
        if baseline['id'] != expected_id:
            if baseline['payload'].get('previous_experiment_id') == expected_id:
                return novig_week_status(db)
            raise workspace.SelectionError('The active Novig Paper run changed. Refresh its status before starting a fresh run.')
        novig_paper_automation.activation_lock(db, baseline['id'])
        opened = db.execute('SELECT clock_timestamp() AS now').fetchone()['now'].astimezone(timezone.utc)
        expires = min(min(stamp(row['payload']['expires_at']), row['cutoff_at'] or stamp(row['payload']['expires_at']))
                      for row in configs.values())
        if opened >= expires:
            raise workspace.SelectionError('This Novig Paper run has no remaining decision window.')
        if set(configs) != {key for key, _, _ in NOVIG_VARIANTS} or any(row['cutoff_at'] for row in configs.values()):
            raise workspace.SelectionError('The saved Novig Paper variants already have a retirement or are incomplete.')
        db.execute('''INSERT INTO public.paper_campaign_retirement(campaign_id,cutoff_at,recorded_at)
            SELECT unnest(%s::text[]),%s,%s''', ([row['id'] for row in configs.values()], opened, opened))
        parent = None
        for key, _, _ in NOVIG_VARIANTS:
            config = dict(configs[key]['payload'], activation_at=opened.isoformat(),
                          prospective_start_at=opened.isoformat(), expires_at=expires.isoformat(),
                          start_date=opened.astimezone(EASTERN).date().isoformat(),
                          end_date=expires.astimezone(EASTERN).date().isoformat(),
                          previous_experiment_id=baseline['id'])
            if parent:
                config['parent_experiment_id'] = parent
            else:
                config['candidate_policy'] = 'recheck_above_floor_1'
            identity = paper_campaigns.hashed(config)
            insert_registration(db, identity, config, created_at=opened)
            parent = parent or identity
        carry_control_for_reset(db, baseline['id'], parent, at=opened)
        _notify_novig_week(db)
        return novig_week_status(db)


def carry_control_for_reset(db, prior_campaign_id, next_campaign_id, *, at):
    disposable(db)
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


def activate_orders(db):
    disposable(db)
    with db.transaction():
        lock_active_control(db)
        campaign = _campaign(db)
        activation_lock(db, campaign['id'])
        db.execute('''INSERT INTO public.novig_paper_activation(campaign_id,activated_at)
            VALUES (%s,clock_timestamp()) ON CONFLICT (campaign_id) DO NOTHING''', (campaign['id'],))
        return control(db)
