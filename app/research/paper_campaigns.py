"""UI-authored daily paper schedules and exact daily/weekly comparisons."""
from bisect import bisect_right
from datetime import date, datetime, time, timedelta, timezone
from fractions import Fraction as F
import re
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from app.collection.current_policy import SPORTS
from app.storage.store import encoded, hashed, stamp
from . import experiment, mens_d1, paper, paper_depth, paper_evidence, paper_report_stats, records, workspace

VERSION = 'ncaab-paper-campaign-1'
SIZING_VERSION = 'ncaab-paper-campaign-2'
ALL_SPORTS = 'all-sports'
ALL_SPORTS_VERSION = 'all-sports-paper-campaign-1'
QUALITY_VERSION = 'paper-quote-age-at-receipt-1'
REPLAY_FAILED = 'paper_campaign_replay_failed'
REPLAY_FAILURE_CODES = frozenset((REPLAY_FAILED, 'replay_evaluation_size_limit', 'replay_research_retention_full',
                                  'replay_database_storage_limit', 'replay_disk_free_floor'))
WIN_10_CAMPAIGN = '521543a8363cd0a945e792726e387a23b2003e743fe7364945cd2ebfb5d65864'
WIN_25_OFFICIAL_CAMPAIGN = '70fd98eb815f74c49e4b81751afdb1a1c174e8e6a7529f019e10d54169ec540a'
WIN_25_REPORTING_START = '2026-12-01'
WIN_25_REPLAY_START = '2026-12-01T15:50:00+00:00'
EASTERN = ZoneInfo('America/New_York')
VARIANTS = paper_report_stats.VARIANTS
MODES = ('fixed_profit', 'kelly')
AGE_BUCKETS = ('up_to_60', 'over_60_to_300', 'over_300', 'unknown', 'future')
DEFAULT_ODDS_EDGES = ('200', '300', '500', '1000')
NOVIG_WEEK = 'novig-final-ten-minutes-1'
NOVIG_WEEK_NAME = 'Novig · Final 10 Minutes'
NOVIG_VENUE_POLICY = dict(version='paper-venue-allowlist-1', allow=['novig'])
NOVIG_VARIANTS = (
    ('win_25', 'Win $25 baseline', '25'),
    ('win_5', 'Win $5 comparison', '5'),
    ('post_only', 'Post-only comparison', '25'),
)


def _reporting_window(identity):
    # Apply the verified Dec 1 anchor to new reports under the registered campaign.
    # Its content-addressed configuration and earlier snapshots remain immutable.
    if identity == WIN_25_OFFICIAL_CAMPAIGN:
        return dict(reporting_start_date=WIN_25_REPORTING_START,
                    active_retained_replay_start_at=WIN_25_REPLAY_START)
    return {}


def _cutoff(value):
    if not isinstance(value, str) or not re.fullmatch(
            r'\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d{1,6})?)?(?:Z|[+-]\d\d:\d\d)', value):
        raise workspace.SelectionError('Enter a cutoff with a date, time and time zone offset.')
    try:
        return stamp(value).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise workspace.SelectionError('Enter a valid cutoff with a date, time and time zone offset.') from None


def _odds_edges(value):
    invalid = 'Use one to twelve increasing whole-number odds boundaries above +100.'
    if not isinstance(value, list) or not 1 <= len(value) <= 12 or any(
        not isinstance(edge, str) or not re.fullmatch(r'\+?[0-9]{1,9}', edge) for edge in value
    ):
        raise workspace.SelectionError(invalid)
    edges = list(map(int, value))
    if edges[0] <= 100 or edges != sorted(set(edges)):
        raise workspace.SelectionError(invalid)
    return tuple(map(str, edges))


def configuration(body):
    if not isinstance(body, dict):
        raise workspace.SelectionError('Provide an experiment configuration.')
    fields = {'name', 'start_date', 'end_date', 'minimum_ev', 'bucket_edges'}
    kelly_fields = {'kelly_multiplier', 'reference_bankroll_usd'}
    legacy = set(body) == fields | kelly_fields
    scope = mens_d1.SCOPE
    scope_options = {}
    sizing = {}
    portfolios = list(VARIANTS)
    if not legacy:
        mode = body.get('sizing_mode')
        scope = body.get('scope')
        native_depth = body.get('depth_policy') == paper_depth.NATIVE_CAMPAIGN_POLICY
        live_net = body.get('depth_policy') == paper_depth.LIVE_NET_POLICY
        if mode not in MODES or scope not in (mens_d1.SCOPE, ALL_SPORTS):
            raise workspace.SelectionError('Choose a supported experiment scope and sizing mode.')
        fields |= {'sizing_mode', 'scope', 'portfolios'}
        if scope == ALL_SPORTS:
            scope_options['leagues'] = list(SPORTS)
        if 'market_scope' in body:
            fields.add('market_scope')
            if body['market_scope'] != paper.MAIN_SPREADS_TOTALS:
                raise workspace.SelectionError('Choose a supported experiment market scope.')
            scope_options['market_scope'] = paper.MAIN_SPREADS_TOTALS
        if 'alternate_odds_below' in body:
            fields.add('alternate_odds_below')
            cap = body['alternate_odds_below']
            if ('market_scope' not in scope_options or not isinstance(cap, str)
                    or not re.fullmatch(r'\+?[0-9]{1,9}', cap) or int(cap) <= 100):
                raise workspace.SelectionError('Enter whole-number alternate odds above +100 for spreads and totals.')
            scope_options['alternate_odds_below'] = str(int(cap))
        selected = body.get('portfolios')
        if (not isinstance(selected, list) or not selected or any(v not in VARIANTS for v in selected)
                or len(selected) != len(set(selected))):
            raise workspace.SelectionError('Choose one or both supported venue portfolios.')
        portfolios = [v for v in VARIANTS if v in selected]
        sizing['sizing_mode'] = mode
        if 'portfolio_rule' in body:
            fields.add('portfolio_rule')
            if native_depth:
                if body['portfolio_rule'] != paper.MAIN_FIRST_SIDE_AND_TOTAL or portfolios != ['best_venue']:
                    raise workspace.SelectionError('Choose Best venue for the main-first side and total rule.')
            elif body['portfolio_rule'] != paper.MAIN_FIRST_ONE_PER_GAME or portfolios != ['best_venue']:
                raise workspace.SelectionError('Choose Best venue for the one-bet-per-game rule.')
            sizing['portfolio_rule'] = body['portfolio_rule']
        if mode == 'fixed_profit':
            fields |= {'target_profit_usd', 'kelly_comparison'}
            comparison = body.get('kelly_comparison')
            if not isinstance(comparison, bool):
                raise workspace.SelectionError('Choose whether to include a Kelly comparison.')
            try:
                target = workspace.assumptions({'reference_bankroll_usd': body.get('target_profit_usd')})
            except workspace.SelectionError:
                raise workspace.SelectionError('Enter a positive fixed profit target in dollars.') from None
            sizing.update(kelly_comparison=comparison, target_profit_usd=target['reference_bankroll_usd'],
                          sizing_rule=paper.FIXED_PROFIT_RULE)
        if mode == 'kelly' or sizing.get('kelly_comparison'):
            fields |= kelly_fields
            sizing['kelly_rule'] = paper.KELLY_RULE
        if 'minimum_stake_usd' in body:
            fields.add('minimum_stake_usd')
            try:
                minimum = workspace.assumptions({'reference_bankroll_usd': body['minimum_stake_usd']})
            except workspace.SelectionError:
                raise workspace.SelectionError('Enter a positive minimum stake in dollars.') from None
            sizing['minimum_stake_usd'] = minimum['reference_bankroll_usd']
        if 'odds_bucket_edges' in body:
            fields.add('odds_bucket_edges')
            odds_edges = _odds_edges(body['odds_bucket_edges'])
            if odds_edges != DEFAULT_ODDS_EDGES:
                sizing['odds_bucket_edges'] = list(odds_edges)
        if 'depth_policy' in body:
            fields.add('depth_policy')
            depth_policy = body['depth_policy']
            win25 = (scope == ALL_SPORTS and mode == 'fixed_profit'
                     and sizing.get('target_profit_usd') == '25' and not sizing.get('kelly_comparison'))
            if native_depth:
                if (not win25 or sizing.get('portfolio_rule') != paper.MAIN_FIRST_SIDE_AND_TOTAL
                        or {'market_scope', 'alternate_odds_below', 'minimum_stake_usd'} & body.keys()):
                    raise workspace.SelectionError(
                        'Official native depth requires all sports, Win $25, and one side and one total per game.')
            elif live_net:
                if (not win25 or sizing.get('portfolio_rule') != paper.MAIN_FIRST_ONE_PER_GAME
                        or {'market_scope', 'alternate_odds_below', 'minimum_stake_usd',
                            'retained_replay_start_at'} & body.keys()):
                    raise workspace.SelectionError('Use Win $25, main lines and one trade per game for the after-fee window.')
            elif (not win25 or depth_policy not in (paper_depth.VERSION, paper_depth.ALL_SPORTS_VERSION)
                    or sizing.get('portfolio_rule') != paper.MAIN_FIRST_ONE_PER_GAME
                    or scope_options.get('market_scope') != paper.MAIN_SPREADS_TOTALS):
                raise workspace.SelectionError(
                    'Public book depth requires Win $25, Spreads and totals, and one trade per game.')
            sizing['depth_policy'] = depth_policy
            if depth_policy in (paper_depth.ALL_SPORTS_VERSION, paper_depth.NATIVE_CAMPAIGN_POLICY,
                                paper_depth.LIVE_NET_POLICY):
                fields.add('prospective_start_at')
                scope_options['prospective_start_at'] = _cutoff(body.get('prospective_start_at')).isoformat()
                if 'retained_replay_start_at' in body:
                    fields.add('retained_replay_start_at')
                    scope_options['retained_replay_start_at'] = _cutoff(body['retained_replay_start_at']).isoformat()
                if not (native_depth or live_net) and (scope_options.get('alternate_odds_below') != '400'
                                         or 'minimum_stake_usd' in sizing):
                    raise workspace.SelectionError('All-sports depth requires alternates below +400 and no minimum stake.')
            else:
                scope_options['leagues'] = list(paper_depth.LEAGUES)
        if set(body) != fields:
            raise workspace.SelectionError('Provide the dates, EV rules and inputs for the selected sizing modes.')
    start, end = map(date.fromisoformat, (workspace.game_day(body['start_date']), workspace.game_day(body['end_date'])))
    if end < start:
        raise workspace.SelectionError('End date must be on or after start date.')
    if retained := scope_options.get('retained_replay_start_at'):
        prospective = scope_options['prospective_start_at']
        if not stamp(retained) < stamp(prospective) or _target_day(retained) != start or _target_day(prospective) > end:
            raise workspace.SelectionError('Choose a retained T−10 cutoff on the first game date and a later prospective cutoff within the game dates.')
    if (end-start).days >= 366:
        raise workspace.SelectionError('Choose an experiment period of up to one year.')
    if not isinstance(body['name'], str) or not 1 <= len(body['name'].strip()) <= 120:
        raise workspace.SelectionError('Use an experiment name of 1–120 characters.')
    values = workspace.assumptions({k: body[k] for k in workspace.ASSUMPTIONS if k in body})
    if sizing.get('depth_policy') == paper_depth.LIVE_NET_POLICY and F(values['minimum_ev']) != F(3, 100):
        raise workspace.SelectionError('The after-fee window requires EV above 3%.')
    if (sizing.get('depth_policy') in (paper_depth.ALL_SPORTS_VERSION, paper_depth.NATIVE_CAMPAIGN_POLICY)
            and F(values['minimum_ev']) != paper.MINIMUM):
        raise workspace.SelectionError('All-sports depth requires a 4% minimum EV.')
    edges = body['bucket_edges']
    if not isinstance(edges, list) or not edges or len(edges) > 12:
        raise workspace.SelectionError('Provide between one and twelve ascending EV boundaries.')
    try:
        boundaries = [F(v) for v in edges if isinstance(v, str) and len(v) <= 32]
    except (ValueError, ZeroDivisionError):
        raise workspace.SelectionError('Use numeric EV boundaries.') from None
    if (len(boundaries) != len(edges) or boundaries != sorted(set(boundaries))
            or boundaries[0] != F(values['minimum_ev']) or boundaries[-1] > 100):
        raise workspace.SelectionError('EV boundaries must increase from the selected minimum, with no gaps.')
    version = ALL_SPORTS_VERSION if scope == ALL_SPORTS else SIZING_VERSION
    return dict(version=VERSION if legacy else version, name=body['name'].strip(),
                start_date=str(start), end_date=str(end), **values, **sizing, **scope_options,
                bucket_edges=[str(v) for v in boundaries], timezone='America/New_York',
                scope=scope, portfolios=portfolios, execution='paper_only')


def modes(config):
    primary = config.get('sizing_mode', 'kelly')
    return [primary, 'kelly'] if config.get('kelly_comparison') else [primary]


def create_live(db, body):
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
                identity = hashed(config)
                insert_registration(db, identity, config, created_at=opened)
                parent = parent or identity
            _notify_novig_week(db)
        return novig_week_status(db)


def _notify_novig_week(db):
    from app.storage.paper_t10_trail import UPDATES_CHANNEL

    db.execute('SELECT pg_notify(%s,%s)', (UPDATES_CHANNEL, 'novig_week_activated'))


def novig_week_archived(db):
    """An archived latest week must never look like an invitation to activate a new one."""
    latest = db.execute('''SELECT a.campaign_id FROM public.paper_campaign c
        LEFT JOIN public.paper_campaign_archive a ON a.campaign_id=c.id
        WHERE c.payload->>'experiment_policy'=%s AND c.payload->>'variant'='win_25'
        ORDER BY c.created_at DESC,c.id LIMIT 1''', (NOVIG_WEEK,)).fetchone()
    return bool(latest and latest['campaign_id'])


def _novig_week_configs(db, campaign_id=None):
    # Pick the real latest baseline before filtering, so archiving never revives a predecessor.
    configs = {row['payload']['variant']: row for row in db.execute('''
        WITH baseline AS (
            SELECT id FROM public.paper_campaign
            WHERE payload->>'experiment_policy'=%s AND payload->>'variant'='win_25'
              AND (%s::text IS NULL OR id=%s)
            ORDER BY created_at DESC,id LIMIT 1
        )
        SELECT c.id,c.payload,r.cutoff_at FROM public.visible_paper_campaign c
        JOIN baseline b ON c.id=b.id OR c.payload->>'parent_experiment_id'=b.id
        LEFT JOIN public.paper_campaign_retirement r ON r.campaign_id=c.id
        WHERE c.payload->>'experiment_policy'=%s''', (NOVIG_WEEK, campaign_id, campaign_id, NOVIG_WEEK))}
    if campaign_id and not configs:
        raise workspace.UnknownSelection('Unknown Novig Paper run.')
    return configs


def restart_novig_week(db, expected_id):
    """Open the next prospective run without rewriting the prior run or its results."""
    from . import novig_paper_automation, paper_board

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
            identity = hashed(config)
            insert_registration(db, identity, config, created_at=opened)
            parent = parent or identity
        novig_paper_automation.carry_control_for_reset(db, baseline['id'], parent, at=opened)
        _notify_novig_week(db)
        return novig_week_status(db)


def novig_end_reason(expires, cutoff, at):
    """A reset retires the old run at its cutoff, even before its next poll."""
    if cutoff is not None and cutoff <= expires and at >= cutoff:
        return 'paper_campaign_retired'
    if at >= expires:
        return 'paper_campaign_expired'
    return None


def novig_week_status(db, campaign_id=None):
    configs = _novig_week_configs(db, campaign_id)
    if not configs:
        return dict(state='archived' if novig_week_archived(db) else 'unconfigured',
                    name=NOVIG_WEEK_NAME, venue_policy=NOVIG_VENUE_POLICY,
                    execution='paper_only', variants=[], collector=None)
    baseline = configs['win_25']
    config = baseline['payload']
    opened, expires = stamp(config['activation_at']), stamp(config['expires_at'])
    now = experiment.utc()
    cutoff = baseline['cutoff_at']
    reason = novig_end_reason(expires, cutoff, now)
    state = 'stopped' if reason == 'paper_campaign_retired' else 'expired' if reason else 'active'
    collector = db.execute('''SELECT checked_at,due_games,next_window_at
        FROM public.paper_novig_week_collector WHERE campaign_id=%s''', (baseline['id'],)).fetchone()
    if collector:
        collector = {key: value.isoformat() if isinstance(value, datetime) else value
                     for key, value in collector.items()}
        if collector['next_window_at']:
            collector['next_window_at_eastern'] = stamp(collector['next_window_at']).astimezone(EASTERN).isoformat()
    variants = [dict(id=configs[key]['id'], key=key, name=name, target_profit_usd=target)
                for key, name, target in NOVIG_VARIANTS]
    previous = config.get('previous_experiment_id')
    if previous and not db.execute('SELECT 1 FROM public.visible_paper_campaign WHERE id=%s', (previous,)).fetchone():
        previous = None
    return dict(state=state, id=baseline['id'], name=config['name'], execution=config['execution'],
                activation_at=opened.isoformat(), expires_at=expires.isoformat(),
                activation_at_eastern=opened.astimezone(EASTERN).isoformat(),
                expires_at_eastern=expires.astimezone(EASTERN).isoformat(),
                previous_experiment_id=previous,
                stop_at=cutoff.isoformat() if cutoff else None,
                venue_policy=config['venue_policy'], variants=variants, collector=collector)


def registration(db, body, *, discoverable=True):
    if not isinstance(body, dict):
        raise workspace.SelectionError('Provide an experiment configuration.')
    ancestor = body.get('supersedes')
    if 'supersedes' in body and (not isinstance(ancestor, str) or not workspace.HASH.fullmatch(ancestor)):
        raise workspace.SelectionError('Select the experiment to revise.')
    config = configuration({k: v for k, v in body.items() if k != 'supersedes'})
    if ancestor:
        previous = db.execute('SELECT payload FROM public.visible_paper_campaign WHERE id=%s', (ancestor,)).fetchone()
        if previous is None:
            raise workspace.UnknownSelection('Unknown experiment to revise.')
        prior_config = previous['payload']
        if prior_config.get('experiment_policy') == NOVIG_WEEK:
            raise workspace.SelectionError('The Novig paper week has an immutable strategy and activation interval.')
        if prior_config.get('depth_policy') != config.get('depth_policy'):
            raise workspace.SelectionError('Save a different execution policy as a separate experiment.')
        prior = {k: v for k, v in prior_config.items() if k not in ('supersedes', 'discoverable')}
        if (config == prior or prior['version'] == VERSION
                and config == dict(prior, version=SIZING_VERSION, sizing_mode='kelly', kelly_rule=paper.KELLY_RULE)):
            return ancestor, prior_config, True
        if db.execute('SELECT 1 FROM public.paper_campaign_retirement WHERE campaign_id=%s', (ancestor,)).fetchone():
            raise workspace.SelectionError('Save a new experiment when revisiting a retired campaign.')
        config['supersedes'] = ancestor
    if discoverable:
        config['discoverable'] = True
    identity = hashed(config)
    exists = db.execute('SELECT 1 FROM public.paper_campaign WHERE id=%s', (identity,)).fetchone() is not None
    if exists and not db.execute('SELECT 1 FROM public.visible_paper_campaign WHERE id=%s', (identity,)).fetchone():
        raise workspace.SelectionError('Choose a new name for this archived experiment.')
    return identity, config, exists


def insert_registration(db, identity, config, *, created_at=None):
    size = len(encoded(config))
    if config.get('depth_policy') == paper_depth.LIVE_NET_POLICY:
        # A live ledger registers the policy without reserving replay evidence.
        experiment._storage_runway(db, size)
    else:
        workspace._admit(db, size)
    db.execute('''INSERT INTO public.paper_campaign VALUES (%s,COALESCE(%s,clock_timestamp()),%s,%s)
        ON CONFLICT DO NOTHING''', (identity, created_at, Jsonb(config), size))


def retire(db, identity, body):
    if not isinstance(body, dict) or set(body) != {'cutoff_at'}:
        raise workspace.SelectionError('Choose an experiment retirement cutoff.')
    requested = _cutoff(body['cutoff_at']) if body['cutoff_at'] is not None else None
    with db.transaction():
        records._writer_lock(db)
        campaign = db.execute('SELECT payload FROM public.visible_paper_campaign WHERE id=%s', (identity,)).fetchone()
        if not campaign:
            raise workspace.UnknownSelection('Unknown scheduled experiment.')
        if campaign['payload'].get('parent_experiment_id'):
            identity = campaign['payload']['parent_experiment_id']
        prior = db.execute('''SELECT cutoff_at,recorded_at AS retirement_recorded_at FROM public.paper_campaign_retirement
            WHERE campaign_id=%s''', (identity,)).fetchone()
        if prior:
            if requested is not None and requested != prior['cutoff_at']:
                raise workspace.SelectionError('This experiment already has a retirement cutoff.')
            return dict(id=identity, **_retirement(prior))
        now = db.execute('SELECT clock_timestamp() now').fetchone()['now']
        cutoff = requested if requested is not None else now
        if cutoff < now:
            raise workspace.SelectionError('The retirement cutoff must be now or later.')
        db.execute('''INSERT INTO public.paper_campaign_retirement(campaign_id,cutoff_at,recorded_at)
            SELECT id,%s,%s FROM public.paper_campaign
            WHERE id=%s OR payload->>'parent_experiment_id'=%s''', (cutoff, now, identity, identity))
    return dict(id=identity, **_retirement(dict(cutoff_at=cutoff, retirement_recorded_at=now)))


def _retirement(row):
    return dict(cutoff_at=row['cutoff_at'].astimezone(timezone.utc).isoformat(),
                recorded_at=row['retirement_recorded_at'].astimezone(timezone.utc).isoformat())


def _retirement_fields(row):
    return {'retirement': _retirement(row)} if row['cutoff_at'] else {}


def _target_day(at):
    # Game dates refer to kickoff. T−10 may fall on the previous Eastern day.
    return (stamp(at) + timedelta(seconds=paper.POLICY['target_seconds_before_start'])).astimezone(EASTERN).date()


def replay_failure(reason):
    return (reason if reason in REPLAY_FAILURE_CODES else REPLAY_FAILED) if reason else None


def select(tickets, minimum, variant, portfolio_rule=None):
    eligible = [t for t in tickets if F(t['screen_ev']) >= minimum and F(t['ev']) >= minimum]
    if variant == 'all_venues' and portfolio_rule is None:
        return eligible
    return paper.best_tickets(eligible, portfolio_rule)


def _expected_roi(profit, stake):
    roi = profit / stake if stake else None
    return dict(expected_roi=str(roi) if roi is not None else None,
                expected_roi_percent=paper.money(roi * 100) if roi is not None else None)


def _selection_rows(tickets, report, variant):
    grades = {t['id']: t for t in report['portfolios'][variant]['tickets']} if report else {}
    for ticket in tickets:
        if ticket['id'] in grades:
            yield grades[ticket['id']]
            continue
        committed = F(ticket.get('cash_commitment_usd', ticket['stake_usd']))
        profit = ticket.get('expected_profit_exact_usd')
        yield dict(game_id=ticket['game_id'], posted_odds=ticket.get('posted_odds'),
                   grade=dict(state='pending'), stake_exact_usd=str(committed),
                   expected_profit_exact_usd=str(F(profit) if profit is not None else committed * F(ticket['ev'])))


def _selection_summary(tickets, odds_edges):
    stake = sum((F(t['stake_exact_usd']) for t in tickets), F())
    profit = sum((F(t['expected_profit_exact_usd']) for t in tickets), F())
    return paper_report_stats._money(dict(tickets=len(tickets), odds_buckets=odds_buckets(tickets, odds_edges),
                                    **_expected_roi(profit, stake)), stake=stake, expected_profit=profit)


def _analysis_summary(tickets):
    summary = paper_report_stats._summary(tickets)
    summary.update(_expected_roi(F(summary['expected_profit_exact_usd']), F(summary['stake_exact_usd'])))
    gap = (F(summary['pnl_exact_usd']) - F(summary['resolved_expected_profit_exact_usd'])
           if summary['resolved'] else None)
    return paper_report_stats._money(summary, pnl_vs_expected=gap)


def _odds_bucket(value, boundaries):
    try:
        odds = F(str(value))
    except (ValueError, ZeroDivisionError):
        return -1
    if abs(odds) < 100:
        return -1
    if abs(odds) == 100:
        return 1
    if odds < 0:
        return 0
    return 2 + bisect_right(boundaries, odds)


def odds_buckets(tickets, edges=DEFAULT_ODDS_EDGES):
    """Partition the selected portfolio by the saved target quote's American odds."""
    boundaries = tuple(map(int, edges))
    bands = [('favorites', 'Favorites (below −100)'), ('even_money', 'Even money (±100)')]
    for low, high in zip((100, *boundaries), boundaries):
        label = 'Over +100' if low == 100 else f'+{low}'
        bands.append((f'plus_{low}_to_{high}', f'{label} to under +{high}'))
    bands.extend([(f'plus_{boundaries[-1]}_and_up', f'+{boundaries[-1]} or longer'),
                  ('unavailable', 'Unavailable odds')])
    groups = [[] for _ in bands]
    for ticket in tickets:
        groups[_odds_bucket(ticket.get('posted_odds'), boundaries)].append(ticket)
    buckets = [dict(id=key, label=label, summary=_analysis_summary(group))
               for (key, label), group in zip(bands, groups) if key != 'unavailable' or group]
    stakes = [F(bucket['summary']['stake_exact_usd']) for bucket in buckets]
    total_stake = sum(stakes, F())
    for bucket, stake in zip(buckets, stakes):
        share = stake / total_stake if total_stake else None
        bucket.update(stake_share=str(share) if share is not None else None,
                      stake_share_percent=paper.money(share * 100) if share is not None else None)
    return buckets


def analysis(tickets, edges, variant, portfolio_rule=None):
    edges = list(map(F,edges))
    selected = select(tickets, edges[0], variant, portfolio_rule)
    buckets = []
    for i, lower in enumerate(edges):
        upper = edges[i+1] if i+1<len(edges) else None
        group = [t for t in selected if F(t['screen_ev'])>=lower and (upper is None or F(t['screen_ev'])<upper)]
        buckets.append(dict(minimum=str(lower),maximum=str(upper) if upper else None,
                            summary=_analysis_summary(group)))
    thresholds = [dict(minimum=str(edge), summary=_analysis_summary(select(tickets, edge, variant, portfolio_rule)))
                  for edge in edges]
    return dict(summary=_analysis_summary(selected), buckets=buckets, thresholds=thresholds)


def _age_bucket(age):
    if age is None:
        return 'unknown'
    if age < 0:
        return 'future'
    if age <= 60:
        return 'up_to_60'
    if age <= 300:
        return 'over_60_to_300'
    return 'over_300'


def analysis_tickets(document, report):
    source = {t['id']: t for t in document['report']['portfolios']['all_venues']['tickets']}
    witnesses = document.get('witnesses') or {}
    tickets = []
    for ticket in report['portfolios']['all_venues']['tickets']:
        original = source[ticket['id']]
        reference_age_bucket = original.get('reference_age_bucket')
        if reference_age_bucket is None:
            witness = witnesses.get(ticket['id'])
            calculation = workspace._sized_calculation(witness) if witness else {}
            reference_age_bucket = _age_bucket(paper_evidence.reference_age(calculation))
        tickets.append(dict(ticket, screen_ev=original['screen_ev'],
            target_age_bucket=_age_bucket(paper_evidence.age_at_receipt(original.get('times') or {})),
            reference_age_bucket=reference_age_bucket))
    return tickets


def quality(tickets, edges, variant, *, inputs, portfolio_rule=None):
    selected = select(tickets, F(edges[0]), variant, portfolio_rule)
    fresh = [t for t in tickets if t['target_age_bucket'] == 'up_to_60']
    version_inputs = [QUALITY_VERSION, inputs, edges, variant]
    if portfolio_rule is not None:
        version_inputs.append(portfolio_rule)
    return dict(rule=QUALITY_VERSION, version=hashed(version_inputs),
        target_age_boundary_seconds=60,
        target_age_clock='Original target quote receipt minus provider book update time, inclusive from 0 to 60 seconds.',
        reference_age_clock='Oldest age across the required exact reference inputs, using each original receipt and book update time.',
        provenance={origin: analysis([t for t in tickets if t['capture_origin'] == origin], edges, variant, portfolio_rule)
                    for origin in ('frozen', 'reconstructed')},
        target_quote_age=paper_report_stats._breakdown(selected, 'target_age_bucket', AGE_BUCKETS),
        reference_quote_age=paper_report_stats._breakdown(selected, 'reference_age_bucket', AGE_BUCKETS),
        fresh_target_only=analysis(fresh, edges, variant, portfolio_rule))


def _window_analysis(tickets, edges, variant, *, inputs, portfolio_rule=None):
    result = analysis(tickets, edges, variant, portfolio_rule)
    return dict(result, quality=quality(tickets, edges, variant, inputs=inputs, portfolio_rule=portfolio_rule))


def _snapshot_reports(db, run_ids):
    if not run_ids:
        return {}
    rows = db.execute('''SELECT r.id,r.payload#>'{report,portfolios,all_venues,tickets}' tickets,
        (SELECT jsonb_agg(jsonb_build_object('status',game->'status',
            'coverage',jsonb_build_object('incomplete',game#>'{coverage,incomplete}'),
            'sizing_exclusions',game->'sizing_exclusions','depth_comparison',game->'depth_comparison',
            'depth_receipt_id',game->'depth_receipt_id','depth_metrics',game->'depth_metrics',
            'native_depth_status',game->'native_depth_status','official_depth_usable',game->'official_depth_usable',
            'native_retention_audit',jsonb_build_object('full_size_in_band_venues',game#>'{native_retention_audit,full_size_in_band_venues}'),
            'tickets',game->'tickets')) FROM
            jsonb_array_elements(r.payload#>'{report,games}') game) games
        FROM public.research_workspace_run r WHERE r.id=ANY(%s)''', (list(run_ids),))
    return {row['id']: dict(games=row['games'] or [], portfolios=dict(all_venues=dict(tickets=row['tickets'])))
            for row in rows}


def snapshot_document(db, run_id):
    return dict(report=_snapshot_reports(db, [run_id])[run_id])


def sizing_comparison(reports, minimum, variant, *, details=False, portfolio_rule=None):
    if not all(mode in reports and any(g['status'] in paper_report_stats.CAPTURED for g in reports[mode]['games'])
               for mode in MODES):
        return None
    pools = {mode: reports[mode]['portfolios']['all_venues']['tickets'] for mode in MODES}
    qualified = {mode: {ticket['frozen_quote_id']: ticket for ticket in pools[mode]} for mode in MODES}
    selected = {mode: {ticket['frozen_quote_id']: ticket for ticket in select(pools[mode], minimum, variant, portfolio_rule)}
                for mode in MODES}
    fixed, kelly = (qualified[mode].keys() for mode in MODES)
    fixed_selected, kelly_selected = (selected[mode].keys() for mode in MODES)
    by_bet = {mode: {ticket['equivalent_bet_id']: ticket['venue'] for ticket in selected[mode].values()}
              for mode in MODES}
    fixed_bets, kelly_bets = (by_bet[mode] for mode in MODES)
    counts = dict(jointly_qualifying_quotes=len(fixed & kelly),
        fixed_profit_only_qualifying_quotes=len(fixed - kelly), kelly_only_qualifying_quotes=len(kelly - fixed),
        jointly_selected_quotes=len(fixed_selected & kelly_selected),
        fixed_profit_only_selected_quotes=len(fixed_selected - kelly_selected),
        kelly_only_selected_quotes=len(kelly_selected - fixed_selected),
        venue_changes=sum(fixed_bets[bet] != kelly_bets[bet] for bet in fixed_bets.keys() & kelly_bets.keys())
            if variant == 'best_venue' else 0)
    if not details:
        return counts
    exclusions = {mode: {row['frozen_quote_id']: row for game in reports[mode]['games']
                         for row in (game.get('sizing_exclusions') or [])} for mode in MODES}
    changes = []
    for quote in sorted(fixed | kelly):
        across = {mode: qualified[mode].get(quote) for mode in MODES}
        if (all(across.values()) and across['fixed_profit']['ev'] == across['kelly']['ev']
                and (quote in fixed_selected) == (quote in kelly_selected)):
            continue
        original = across['fixed_profit'] or across['kelly']
        row = {key: original[key] for key in ('frozen_quote_id', 'equivalent_bet_id', 'game_id',
                                              'family', 'line', 'label', 'venue')}
        for mode, ticket in across.items():
            unavailable = exclusions[mode].get(quote, {})
            row[mode] = (dict(qualifies=True, selected=quote in selected[mode], ev=ticket['ev'],
                              venue=ticket['venue'], ticket_id=ticket['id']) if ticket
                         else dict(qualifies=False, selected=False, venue=original['venue'],
                                   ev=unavailable.get('sized_ev'),
                                   reason=unavailable.get('reason', 'not_in_qualifying_pool')))
        changes.append(row)
    return dict(counts=counts, changes=changes)


def sizing_run_detail(db, run, definition, report):
    if not definition['kelly_comparison']:
        return dict(sizing_runs={definition['sizing_mode']: run['id']})
    related = {row['mode']: row['id'] for row in db.execute('''SELECT r.id,d.payload->>'sizing_mode' mode
        FROM public.research_workspace_run r JOIN public.research_workspace_definition d
          ON r.definition_version=d.version
        WHERE r.game_date=%s AND d.payload->>'campaign_id'=%s
          AND d.payload->>'campaign_snapshot'=%s''',
        (run['game_date'], definition['campaign_id'], definition['campaign_snapshot']))}
    other_reports = _snapshot_reports(db, [identity for identity in related.values() if identity != run['id']])
    reports = {mode: report if identity == run['id'] else other_reports[identity]
               for mode, identity in related.items()}
    minimum = F(report['policy']['minimum_ev'])
    portfolio_rule = report['policy'].get('portfolio_rule')
    return dict(sizing_runs=related, sizing_comparison={v: sizing_comparison(reports, minimum, v, details=True,
                                                                            portfolio_rule=portfolio_rule)
                                                     for v in report['policy']['portfolios']})


def index(db, *, active_only=False):
    campaigns = [dict(id=r['id'], **r['payload'], **_retirement_fields(r), **_reporting_window(r['id']))
                 for r in db.execute('''
        SELECT c.id,c.payload,r.cutoff_at,r.recorded_at retirement_recorded_at FROM public.visible_paper_campaign c
        LEFT JOIN public.paper_campaign_retirement r ON r.campaign_id=c.id ORDER BY c.created_at DESC,c.id''')]
    if not active_only:
        return campaigns
    now = experiment.utc()
    return [campaign for campaign in _discovery(campaigns, now)['campaigns'] if not _retired(campaign, now)]


def discovery(db):
    return _discovery(index(db), experiment.utc())


def _retired(campaign, now):
    retirement = campaign.get('retirement')
    return bool((campaign.get('expires_at') and stamp(campaign['expires_at']) <= now)
                or (retirement is not None and stamp(retirement['cutoff_at']) <= now))


def _discovery(campaigns, now):
    parents = {campaign['id']: campaign.get('supersedes') for campaign in campaigns}
    visible = [campaign for campaign in campaigns
               if campaign['id'] == WIN_10_CAMPAIGN or campaign.get('discoverable') is True]
    replaced = set()
    for campaign in visible:
        ancestor = parents[campaign['id']]
        while ancestor and ancestor not in replaced:
            replaced.add(ancestor)
            ancestor = parents.get(ancestor)
    active = [campaign for campaign in visible if campaign['id'] not in replaced]
    successors = {}
    for campaign in active:
        ancestor = parents[campaign['id']]
        while ancestor and ancestor not in successors:
            successors[ancestor] = campaign['id']
            ancestor = parents.get(ancestor)
    preferred = successors.get(WIN_10_CAMPAIGN, WIN_10_CAMPAIGN)
    active.sort(key=lambda campaign: (_retired(campaign, now), campaign['id'] != preferred))
    return dict(campaigns=active, successors=successors)
