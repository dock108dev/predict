"""UI-authored daily paper schedules and exact daily/weekly comparisons."""
from bisect import bisect_right
from collections import Counter
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from fractions import Fraction as F
import re
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from app.collection.current_policy import SPORTS
from app.collection.odds_http import BudgetStop
from app.storage import paper_result_queue as queue
from app.storage.store import encoded, hashed, stamp
from . import mens_d1, paper, paper_depth, paper_evidence, paper_results, paper_venue_coverage, records, workspace
from .paper_first_decisions import (
    pending_first_decisions as pending_first_decisions,
    read_first_decisions as read_first_decisions,
    record_first_decision as record_first_decision,
)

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
VARIANTS = paper_results.VARIANTS
MODES = ('fixed_profit', 'kelly')
AGE_BUCKETS = ('up_to_60', 'over_60_to_300', 'over_300', 'unknown', 'future')
DEFAULT_ODDS_EDGES = ('200', '300', '500', '1000')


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
            elif (not win25 or depth_policy not in (paper_depth.VERSION, paper_depth.ALL_SPORTS_VERSION)
                    or sizing.get('portfolio_rule') != paper.MAIN_FIRST_ONE_PER_GAME
                    or scope_options.get('market_scope') != paper.MAIN_SPREADS_TOTALS):
                raise workspace.SelectionError(
                    'Public book depth requires Win $25, Spreads and totals, and one trade per game.')
            sizing['depth_policy'] = depth_policy
            if depth_policy in (paper_depth.ALL_SPORTS_VERSION, paper_depth.NATIVE_CAMPAIGN_POLICY):
                fields.add('prospective_start_at')
                scope_options['prospective_start_at'] = _cutoff(body.get('prospective_start_at')).isoformat()
                if 'retained_replay_start_at' in body:
                    fields.add('retained_replay_start_at')
                    scope_options['retained_replay_start_at'] = _cutoff(body['retained_replay_start_at']).isoformat()
                if not native_depth and (scope_options.get('alternate_odds_below') != '400'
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


def _initial_check(day, now):
    return max(now, datetime.combine(day, time.min, EASTERN))


def _retained_anchor(db, target_at, leagues, *, official=False):
    checkpoint = '''FROM public.ev_experiment_depth d
        JOIN public.ev_experiment_game g ON g.id=d.game_id AND g.schedule_id=d.schedule_id
        JOIN public.ev_experiment_task t ON t.game_id=g.id AND t.schedule_id=g.schedule_id
          AND t.target_at=d.target_at AND t.checkpoint='late'
        JOIN public.ev_experiment_record r ON r.id=t.result_id AND r.id=g.late_id
        WHERE d.target_at=%s AND d.kind='decision' AND d.known_at<=t.target_at
          AND g.event->>'league'=ANY(%s) AND g.early_id IS NOT NULL AND g.state<>'cancelled'
          AND t.state='captured' AND r.kind='checkpoint' AND r.checkpoint='late'
          AND r.recorded_at BETWEEN t.target_at AND t.deadline_at'''
    target = stamp(target_at)
    if not official:
        return db.execute('SELECT 1 ' + checkpoint + '''
            AND EXISTS (SELECT 1 FROM jsonb_each(d.payload->'observations') ob
                WHERE ob.value->'complete'='true'::jsonb AND ob.value->>'reason' IS NULL)
            LIMIT 1''', (target, leagues)).fetchone() is not None

    from app.storage import experiment_depth

    rows = db.execute('''WITH frozen AS (
        SELECT d.id original_id,g.id game_id,g.schedule_id,t.target_at,t.deadline_at,
            r.id checkpoint_id,r.recorded_at checkpoint_recorded_at
        ''' + checkpoint + ''')
        SELECT s.id,s.known_at FROM frozen f
        JOIN public.ev_experiment_depth_shadow s USING (original_id,game_id,schedule_id,target_at,checkpoint_id)
        JOIN public.ev_experiment_checkpoint_commit w
          USING (checkpoint_id,game_id,schedule_id,target_at,deadline_at,checkpoint_recorded_at)
        WHERE s.reason IS NULL AND s.known_at<=f.target_at AND w.commit_observed_at<=f.deadline_at
        ORDER BY s.id''', (target, leagues))
    for row in rows:
        identity, known = row['id'], row['known_at']
        shadow = experiment_depth.read_shadow_ids(db, [identity])[identity]
        for candidate in shadow['official_shadow']['candidates'].values():
            book = candidate['book']
            levels = book.get('levels')
            if (book['venue'] not in ('kalshi', 'polymarket_us', 'prophetx')
                    or candidate.get('reason') is not None or book.get('reason') is not None
                    or candidate['game_link'].get('status') != 'matched'
                    or not isinstance(candidate.get('reference'), dict)
                    or not levels or levels[0].get('price') is None
                    or not book.get('received_at') or stamp(book['received_at']) > known
                    or not book.get('valid_until') or stamp(book['valid_until']) <= target):
                continue
            if (book.get('receipt_refs')
                    or any(shadow['identity_receipts'].get(ref, {}).get('source') == 'synchronized_native_book'
                           for ref in book.get('identity_receipt_refs', ()))
                    or candidate.get('book_committed_at') and stamp(candidate['book_committed_at']) <= known):
                return True
    return False


def create_live(db, body):
    if not isinstance(body, dict) or set(body) - {'name', 'start_date', 'end_date', 'supersedes'}:
        raise workspace.SelectionError('Enter a name and dates for the live experiment.')
    start = date.fromisoformat(workspace.game_day(body.get('start_date')))
    now = db.execute('SELECT clock_timestamp() now').fetchone()['now']
    if start < now.astimezone(EASTERN).date():
        raise workspace.SelectionError('Choose today or a future start date.')
    start_of_window = datetime.combine(start, time.min, EASTERN) - timedelta(minutes=10)
    policy = dict(body, scope=ALL_SPORTS, portfolios=['best_venue'], sizing_mode='fixed_profit',
                  target_profit_usd='25', kelly_comparison=False, minimum_ev='1/25',
                  bucket_edges=['1/25', '2/25', '3/20', '1/4'], portfolio_rule=paper.MAIN_FIRST_SIDE_AND_TOTAL,
                  depth_policy=paper_depth.NATIVE_CAMPAIGN_POLICY,
                  prospective_start_at=max(now, start_of_window).isoformat(timespec='seconds'))
    return create(db, policy, live=True)


def create(db, body, *, discoverable=True, live=False):
    if not isinstance(body, dict):
        raise workspace.SelectionError('Provide an experiment configuration.')
    ancestor = body.get('supersedes')
    if 'supersedes' in body and (not isinstance(ancestor, str) or not workspace.HASH.fullmatch(ancestor)):
        raise workspace.SelectionError('Select the experiment to revise.')
    config = configuration({k: v for k, v in body.items() if k != 'supersedes'})
    with db.transaction():
        records._writer_lock(db)
        if ancestor:
            previous = db.execute('SELECT payload FROM public.paper_campaign WHERE id=%s', (ancestor,)).fetchone()
            if previous is None:
                raise workspace.UnknownSelection('Unknown experiment to revise.')
            prior_config = previous['payload']
            if prior_config.get('depth_policy') != config.get('depth_policy'):
                raise workspace.SelectionError('Save a different execution policy as a separate experiment.')
            prior = {k: v for k, v in prior_config.items() if k not in ('supersedes', 'discoverable')}
            if (config == prior or prior['version'] == VERSION
                    and config == dict(prior, version=SIZING_VERSION, sizing_mode='kelly', kelly_rule=paper.KELLY_RULE)):
                return dict(id=ancestor, **prior_config)
            if db.execute('SELECT 1 FROM public.paper_campaign_retirement WHERE campaign_id=%s', (ancestor,)).fetchone():
                raise workspace.SelectionError('Save a new experiment when revisiting a retired campaign.')
            config['supersedes'] = ancestor
        if discoverable:
            config['discoverable'] = True
        identity = hashed(config)
        if db.execute('SELECT 1 FROM public.paper_campaign WHERE id=%s', (identity,)).fetchone():
            return dict(id=identity, **config)
        now = db.execute('SELECT clock_timestamp() now').fetchone()['now']
        if not live and config.get('prospective_start_at') and stamp(config['prospective_start_at']) <= now:
            raise workspace.SelectionError('The first eligible T−10 decision cutoff must be in the future.')
        if retained := config.get('retained_replay_start_at'):
            official = config.get('depth_policy') == paper_depth.NATIVE_CAMPAIGN_POLICY
            if stamp(retained) >= now or not _retained_anchor(db, retained, config['leagues'], official=official):
                reason = ('Choose a past T−10 cutoff with a timely committed checkpoint and usable official depth beyond Novig.'
                          if official else 'Choose a past T−10 cutoff with a timely frozen checkpoint and retained native book.')
                raise workspace.SelectionError(reason)
        workspace._admit(db, len(encoded(config)))
        db.execute('INSERT INTO public.paper_campaign VALUES (%s,DEFAULT,%s,%s) ON CONFLICT DO NOTHING',
                   (identity, Jsonb(config), len(encoded(config))))
        day, end = date.fromisoformat(config['start_date']), date.fromisoformat(config['end_date'])
        now = queue.utc()
        while day <= end:
            db.execute('''INSERT INTO public.paper_campaign_day(campaign_id,game_date,next_check_at)
                VALUES (%s,%s,%s) ON CONFLICT DO NOTHING''', (identity, day, _initial_check(day, now)))
            day += timedelta(days=1)
    return dict(id=identity, **config)


def retire(db, identity, body):
    if not isinstance(body, dict) or set(body) != {'cutoff_at'}:
        raise workspace.SelectionError('Choose an experiment retirement cutoff.')
    requested = _cutoff(body['cutoff_at']) if body['cutoff_at'] is not None else None
    with db.transaction():
        records._writer_lock(db)
        if not db.execute('SELECT 1 FROM public.paper_campaign WHERE id=%s', (identity,)).fetchone():
            raise workspace.UnknownSelection('Unknown scheduled experiment.')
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
            VALUES (%s,%s,%s)''', (identity, cutoff, now))
    return dict(id=identity, **_retirement(dict(cutoff_at=cutoff, retirement_recorded_at=now)))


def _retirement(row):
    return dict(cutoff_at=row['cutoff_at'].astimezone(timezone.utc).isoformat(),
                recorded_at=row['retirement_recorded_at'].astimezone(timezone.utc).isoformat())


def _retirement_fields(row):
    return {'retirement': _retirement(row)} if row['cutoff_at'] else {}


def _target_day(at):
    # Game dates refer to kickoff. T−10 may fall on the previous Eastern day.
    return (stamp(at) + timedelta(seconds=paper.POLICY['target_seconds_before_start'])).astimezone(EASTERN).date()


def _definition(parent, job, population, recovery, fingerprint, mode, *, depth_receipts=None, native_depth_refs=None):
    config = job['config']
    values = {key: config[key] for key in workspace.ASSUMPTIONS if key in config}
    proposed = workspace._changed_definition(parent, values)
    if config['scope'] == ALL_SPORTS:
        policy = dict(proposed['policy'], **recovery, league=ALL_SPORTS, leagues=config['leagues'],
                      scope=ALL_SPORTS, scope_version=ALL_SPORTS_VERSION, defer_results=True)
        definition = dict(proposed, policy=policy, designation='scheduled_paper_campaign',
                          registration='Replays the retained provider-tracked schedule across the selected leagues.')
        definition.pop('recorded_at', None)
        subject = 'all-sport'
    else:
        definition = mens_d1.definition(proposed, population, 'scheduled_paper_campaign', recovery=recovery)
        subject = 'men’s D1'
    definition.update(id=job['campaign_id'], title=config['name'], campaign_id=job['campaign_id'],
                      supersedes=parent['version'], template_version=parent['version'])
    threshold = F(config['minimum_ev']) * 100
    if mode == 'kelly':
        sizing = f"using {F(config['kelly_multiplier'])*100}% of full Kelly"
    else:
        sizing = f"targeting {paper.money(F(config['target_profit_usd']))} USD net win profit"
    definition['question'] = f'Which {subject} T−10 paper opportunities qualify at {threshold}% minimum EV {sizing}?'
    policy = definition['policy']
    policy.update({key: config[key] for key in ('prospective_start_at', 'retained_replay_start_at') if key in config})
    if job.get('decision_from_at'):
        policy['decision_from_at'] = job['decision_from_at']
    if job.get('decision_before'):
        policy['decision_before'] = job['decision_before']
    if config['version'] == VERSION:
        fields = [definition['version'], job['campaign_id']]
        if job.get('decision_before'):
            fields.append(policy['decision_before'])
        definition['version'] = hashed(fields)
        return definition
    policy.update(sizing_mode=mode, portfolios=config['portfolios'])
    policy.update({key: config[key] for key in ('minimum_stake_usd', 'portfolio_rule', 'market_scope',
                                               'alternate_odds_below') if key in config})
    if config.get('portfolio_rule') == paper.MAIN_FIRST_ONE_PER_GAME:
        policy['duplicates'] = 'One trade per game; retain the best qualifying venue for the ranked bet.'
    if config.get('depth_policy'):
        definition['official_shadow_attachment'] = True
        policy.update(depth_policy=config['depth_policy'], depth_receipts=depth_receipts or {},
                      execution='paper_only; full target within the frozen limit using public displayed capacity')
        if config['depth_policy'] == paper_depth.NATIVE_CAMPAIGN_POLICY:
            policy.update(native_depth_refs=native_depth_refs or {},
                          duplicates='At most one moneyline or spread and one total per game, selected main first and then by net EV.')
        if config['depth_policy'] == paper_depth.ALL_SPORTS_VERSION:
            policy['depth_execution_version'] = paper_depth.FIXED_PROFIT_VERSION
    if mode == 'fixed_profit':
        for key in ('reference_bankroll_usd', 'kelly_multiplier', 'sizing_scale_usd'):
            policy.pop(key, None)
        policy.update(target_profit_usd=config['target_profit_usd'], sizing_rule=config['sizing_rule'],
                      baseline=None)
    else:
        policy['sizing_rule'] = config['kelly_rule']
    definition.update(sizing_mode=mode, campaign_snapshot=fingerprint,
                      kelly_comparison=config.get('kelly_comparison', False))
    definition['version'] = hashed([definition['version'], job['campaign_id'], fingerprint, policy])
    return definition


def _daily_tasks(db, day, now, leagues, *, begin=None, end=None):
    return list(db.execute('''SELECT g.id,g.schedule_id,g.late_id,t.state,t.last_reason,t.target_at,
        (t.state IN ('pending','claimed') AND t.deadline_at<%s) AS window_closed
        FROM public.ev_experiment_game g JOIN public.ev_experiment_task t ON t.game_id=g.id
        WHERE t.checkpoint='late' AND g.event->>'league'=ANY(%s)
        AND (%s::timestamptz IS NULL OR t.target_at>=%s)
        AND (%s::timestamptz IS NULL OR t.target_at<%s)
        AND ((g.event->>'starts_at')::timestamptz AT TIME ZONE 'America/New_York')::date=%s''',
        (now, leagues, begin, begin, end, end, day)))


def tick(db):
    """Publish one due dated snapshot; no network and no rewritten historical runs."""
    now = queue.utc()
    if queue._late_capture_due(db, now):
        return
    today = now.astimezone(EASTERN).date()
    lease_until = now + timedelta(minutes=15)
    with db.transaction():
        active_ids = [campaign['id'] for campaign in discovery(db)['campaigns']]
        if not active_ids:
            return
        job = db.execute('''SELECT d.*,c.payload config,retirement.cutoff_at FROM public.paper_campaign_day d
            JOIN public.paper_campaign c ON c.id=d.campaign_id
            LEFT JOIN public.paper_campaign_retirement retirement ON retirement.campaign_id=c.id
            WHERE next_check_at<=%s AND (lease_until IS NULL OR lease_until<=%s) AND game_date<=%s
              AND d.campaign_id=ANY(%s)
              AND (d.campaign_id<>%s OR d.game_date>=%s::date)
              AND (retirement.cutoff_at IS NULL OR
                  d.game_date <= (((retirement.cutoff_at + interval '10 minutes' - interval '1 microsecond')
                    AT TIME ZONE 'America/New_York')::date))
              AND (c.payload->>'prospective_start_at' IS NULL OR
                  d.game_date >= ((((COALESCE(c.payload->>'retained_replay_start_at',
                    c.payload->>'prospective_start_at'))::timestamptz + interval '10 minutes')
                    AT TIME ZONE 'America/New_York')::date))
            ORDER BY (game_date >= %s) DESC,next_check_at,game_date
            FOR UPDATE OF d SKIP LOCKED LIMIT 1''',
            (now, now, today, active_ids, WIN_25_OFFICIAL_CAMPAIGN, WIN_25_REPORTING_START, today-timedelta(days=2))).fetchone()
        if job is None:
            return
        key = job['campaign_id'], job['game_date']
        db.execute('UPDATE public.paper_campaign_day SET lease_until=%s WHERE campaign_id=%s AND game_date=%s',
                   (lease_until, *key))
    window = _reporting_window(key[0])
    if str(key[1]) == window.get('reporting_start_date'):
        job['decision_from_at'] = window['active_retained_replay_start_at']
    state, error, run_id, fingerprint = 'waiting_for_evidence', None, job['run_id'], job['fingerprint']
    replays = []
    shadow_refs, attached_runs = None, []
    try:
        with db.transaction():
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            day = str(job['game_date'])
            prospective = job['config'].get('prospective_start_at')
            retained = job['config'].get('retained_replay_start_at')
            begin = job.get('decision_from_at') or retained or prospective
            cutoff = job['cutoff_at']
            end = cutoff if cutoff and job['game_date'] == _target_day(cutoff - timedelta(microseconds=1)) else None
            job['decision_before'] = end.astimezone(timezone.utc).isoformat() if end else None
            all_sports = job['config']['scope'] == ALL_SPORTS
            depth_policy = job['config'].get('depth_policy')
            native_depth = depth_policy == paper_depth.NATIVE_CAMPAIGN_POLICY
            if all_sports:
                tasks = _daily_tasks(db, day, now, job['config']['leagues'], begin=begin, end=end)
                d1_population = mens_d1.daily_population(db, day) if tasks and not native_depth else None
                population = None
            else:
                population = d1_population = mens_d1.daily_population(db, day)
                tasks = _daily_tasks(db, day, now, ['NCAAB'], begin=begin, end=end) if population is not None else []
            if tasks or population is not None or (all_sports and run_id):
                recovery = mens_d1.daily_recovery(db, day, d1_population) if d1_population is not None else {}
                if (begin or end) and recovery.get('recovered_checkpoints'):
                    eligible_ids = {task['id'] for task in tasks
                                    if not retained or task['target_at'] >= stamp(prospective)}
                    recovery = dict(recovery, recovered_checkpoints={
                        identity: evidence for identity, evidence in recovery['recovered_checkpoints'].items()
                        if identity in eligible_ids})
                inputs = [population['revision'] if population is not None else None,
                    sorted(({k: v for k, v in task.items() if k != 'target_at'} for task in tasks),
                           key=lambda task: task['id']), recovery,
                    # A pending task can expire without a write.
                    today > job['game_date']]
                if begin or end:
                    inputs.append(dict(prospective_start_at=prospective, decision_before=job['decision_before']))
                if retained:
                    inputs.append(retained)
                if job.get('decision_from_at'):
                    inputs.append(job['decision_from_at'])
                depth_receipts, native_depth_refs = None, None
                if depth_policy:
                    from app.storage import experiment_depth

                    depth_receipts = experiment_depth.input_ids(db, (
                        (task['id'], task['schedule_id'], task['target_at']) for task in tasks if task['late_id']))
                    inputs.append(depth_receipts)
                    if native_depth:
                        native_depth_refs = paper_depth.shadow_inputs(db, tasks, depth_receipts)
                        inputs.append(native_depth_refs)
                    else:
                        try:
                            with db.transaction():
                                shadow_refs = paper_depth.shadow_inputs(db, tasks, depth_receipts)
                        except Exception as exc:
                            from app.diagnostics import failure
                            failure(__name__, 'paper_campaign_shadow_lookup_failed', exc)
                        if shadow_refs:
                            inputs.append(shadow_refs)
                    if depth_policy == paper_depth.ALL_SPORTS_VERSION:
                        inputs.append(paper_depth.FIXED_PROFIT_VERSION)
                fingerprint = hashed(inputs)
                if fingerprint != job['fingerprint'] or not run_id:
                    parent = workspace._definition(db, workspace.PILOT_VERSION)
                    definitions = [_definition(parent, job, population, recovery, fingerprint, mode,
                                               depth_receipts=depth_receipts, native_depth_refs=native_depth_refs)
                                   for mode in modes(job['config'])]
                    reports = paper.scoped_reports(db, day, [definition['policy'] for definition in definitions],
                                                  population=deepcopy(population), as_of=now.isoformat(), evidence=True)
                    replays = list(zip(definitions, reports, strict=True))
                state = 'published'
        with db.transaction():
            if replays:
                records._writer_lock(db)
            owned = db.execute('''SELECT 1 FROM public.paper_campaign_day WHERE campaign_id=%s
                AND game_date=%s AND lease_until=%s AND lease_until>%s FOR UPDATE''',
                (*key, lease_until, queue.utc())).fetchone()
            if not owned:
                return None
            current_cutoff = db.execute('''SELECT cutoff_at FROM public.paper_campaign_retirement
                WHERE campaign_id=%s''', (key[0],)).fetchone()
            if replays and (current_cutoff or {}).get('cutoff_at') != job['cutoff_at']:
                state, fingerprint = 'deferred_for_campaign_cutoff', job['fingerprint']
            elif replays and queue._late_capture_due(db, queue.utc()):
                state, fingerprint = 'deferred_for_capture', job['fingerprint']
            elif replays:
                run_ids = [workspace._publish(db, day, parent, definition, report, details=False)
                           for definition, report in replays]
                run_id = run_ids[0]
                attached_runs = run_ids
            elif state == 'published' and run_id:
                attached_runs = [run_id]
            _finish(db, job, lease_until, state, run_id, fingerprint, error)
    except Exception as exc:
        from app.diagnostics import failure
        failure(__name__, 'paper_campaign_day_failed', exc)
        reason = REPLAY_FAILED
        if isinstance(exc, workspace.ReplayAdmissionError):
            reason = replay_failure(exc.code)
        elif isinstance(exc, BudgetStop) and str(exc) == 'current_observation_disk_free_floor':
            reason = 'replay_disk_free_floor'
        _finish(db, job, lease_until, 'failed', job['run_id'], job['fingerprint'], reason)
        return None
    # An optional attachment has its own transaction and capacity admission.
    # The campaign's original report and day pointer are already committed.
    if shadow_refs:
        for identity in attached_runs:
            try:
                with db.transaction():
                    if queue._late_capture_due(db, queue.utc()) or not db.execute(
                        'SELECT pg_try_advisory_xact_lock(%s) acquired', (records.LOCK,)
                    ).fetchone()['acquired']:
                        break
                    paper_depth.save_shadows(db, identity, shadow_refs)
            except Exception as exc:
                from app.diagnostics import failure
                failure(__name__, 'paper_campaign_shadow_attachment_failed', exc)
    return run_id


def _finish(db, job, lease_until, state, run_id, fingerprint, error):
    now = queue.utc()
    # Continue checking older days for newly retained original evidence, at a lower cadence.
    recent = job['game_date'] >= now.astimezone(EASTERN).date() - timedelta(days=2)
    interval = timedelta(minutes=15) if recent or state in ('failed', 'deferred_for_capture') else timedelta(days=1)
    if state == 'deferred_for_campaign_cutoff':
        interval = timedelta(0)
    db.execute('''UPDATE public.paper_campaign_day SET lease_until=NULL,next_check_at=%s,
        state=%s,last_error=%s,run_id=%s,fingerprint=%s,updated_at=%s
        WHERE campaign_id=%s AND game_date=%s AND lease_until=%s''',
        (now+interval, state, error, run_id, fingerprint, now, job['campaign_id'], job['game_date'], lease_until))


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
    return paper_results._money(dict(tickets=len(tickets), odds_buckets=odds_buckets(tickets, odds_edges),
                                    **_expected_roi(profit, stake)), stake=stake, expected_profit=profit)


def _analysis_summary(tickets):
    summary = paper_results._summary(tickets)
    summary.update(_expected_roi(F(summary['expected_profit_exact_usd']), F(summary['stake_exact_usd'])))
    gap = (F(summary['pnl_exact_usd']) - F(summary['resolved_expected_profit_exact_usd'])
           if summary['resolved'] else None)
    return paper_results._money(summary, pnl_vs_expected=gap)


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
        target_quote_age=paper_results._breakdown(selected, 'target_age_bucket', AGE_BUCKETS),
        reference_quote_age=paper_results._breakdown(selected, 'reference_age_bucket', AGE_BUCKETS),
        fresh_target_only=analysis(fresh, edges, variant, portfolio_rule))


def _window_analysis(tickets, edges, variant, *, inputs, portfolio_rule=None):
    result = analysis(tickets, edges, variant, portfolio_rule)
    return dict(result, quality=quality(tickets, edges, variant, inputs=inputs, portfolio_rule=portfolio_rule))


def _history(db, identity, game_date=None):
    history = {}
    for run in db.execute('''SELECT r.id,r.game_date,r.recorded_at,d.payload->>'campaign_snapshot' snapshot,
        COALESCE(d.payload->>'sizing_mode','kelly') mode FROM public.research_workspace_run r
        JOIN public.research_workspace_definition d ON r.definition_version=d.version
        WHERE d.payload->>'campaign_id'=%s AND (%s::date IS NULL OR r.game_date=%s)
        ORDER BY r.recorded_at DESC,r.id''', (identity, game_date, game_date)):
        history.setdefault(run['game_date'], []).append(run)
    return history


def _mode_runs(rows, primary_run, primary_mode):
    if not primary_run:
        return {}
    primary = next((row for row in rows if row['id'] == primary_run), None)
    if not primary or not primary['snapshot']:
        return {primary_mode: primary_run}
    return {row['mode']: row['id'] for row in rows if row['snapshot'] == primary['snapshot']}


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
    if not all(mode in reports and any(g['status'] in paper_results.CAPTURED for g in reports[mode]['games'])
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


def view(db, identity, variant=None, mode=None, *, game_date=None, include_comparison=True, history=False):
    if variant is not None and variant not in VARIANTS:
        raise workspace.SelectionError('Select Best venue or All qualifying venues.')
    if mode is not None and mode not in MODES:
        raise workspace.SelectionError('Select fixed profit or Kelly sizing.')
    row = db.execute('''SELECT c.*,r.cutoff_at,r.recorded_at retirement_recorded_at FROM public.paper_campaign c
        LEFT JOIN public.paper_campaign_retirement r ON r.campaign_id=c.id WHERE c.id=%s''', (identity,)).fetchone()
    if not row:
        raise workspace.UnknownSelection('Unknown scheduled experiment.')
    reporting = _reporting_window(identity)
    active_start = reporting.get('reporting_start_date') if game_date is None and not history else None
    config = dict(row['payload'], **_retirement_fields(row), **reporting)
    legacy_depth = config.get('depth_policy') in (paper_depth.VERSION, paper_depth.ALL_SPORTS_VERSION)
    native_depth = config.get('depth_policy') == paper_depth.NATIVE_CAMPAIGN_POLICY
    days, all_tickets, versions = [], [], []
    available_modes = modes(config)
    mode = mode if mode in available_modes else available_modes[0]
    variant = variant if variant in config['portfolios'] else config['portfolios'][0]
    now = queue.utc()
    today = now.astimezone(EASTERN).date()
    snapshots_by_day = _history(db, identity, game_date)
    day_rows = list(db.execute('''SELECT * FROM public.paper_campaign_day WHERE campaign_id=%s
        AND (%s::date IS NULL OR game_date=%s) AND (%s::date IS NULL OR game_date>=%s)
        ORDER BY game_date''', (identity, game_date, game_date, active_start, active_start)))
    run_ids = {day['game_date']: _mode_runs(snapshots_by_day.get(day['game_date'], []), day['run_id'], available_modes[0])
               for day in day_rows}
    compare = include_comparison and config.get('kelly_comparison')
    report_ids = {run for runs in run_ids.values() for key, run in runs.items() if key == mode or compare}
    latest_reports = _snapshot_reports(db, report_ids) if config['version'] != VERSION else {}
    followups = {}
    if legacy_depth:
        from app.storage import experiment_depth

        followups = experiment_depth.followups(db, paper_depth.receipt_ids(
            game for report in latest_reports.values() for game in report['games']))
    edges = config['bucket_edges']
    odds_edges = config.get('odds_bucket_edges', DEFAULT_ODDS_EDGES)
    portfolio_rule = config.get('portfolio_rule')
    comparison = Counter()
    selected_tickets, selected_days = [], 0
    depth_games = []
    begin = config.get('retained_replay_start_at') or config.get('prospective_start_at')
    first_day = _target_day(begin) if begin else None
    last_day = _target_day(row['cutoff_at'] - timedelta(microseconds=1)) if row['cutoff_at'] else None
    for day in day_rows:
        current_day = day['game_date']
        in_window = current_day <= today or game_date is not None
        runs = run_ids[current_day]
        run_id = runs.get(mode)
        if not include_comparison:
            runs = {mode: run_id} if run_id else {}
        snapshots = [dict(id=r['id'], recorded_at=r['recorded_at'].isoformat())
                     for r in snapshots_by_day.get(current_day, []) if r['mode'] == mode]
        replay_state = day['state']
        if first_day and current_day < first_day and not run_id:
            replay_state = 'before_first_decision'
        elif last_day and current_day > last_day and not run_id:
            replay_state = 'retired'
        elif day['lease_until'] and day['lease_until'] > now:
            replay_state = 'replaying'
        elif replay_state == 'scheduled' and current_day <= today:
            replay_state = 'replay_queued'
        entry = dict(date=str(current_day), run_id=run_id, run_ids=runs, state=day['state'],
                     replay_state=replay_state, error=replay_failure(day['last_error']),
                     next_check_at=max(day['next_check_at'], datetime.combine(current_day, time.min, EASTERN)).isoformat(),
                     checked_at=day['updated_at'].isoformat(), snapshots=snapshots,
                     retrospective=current_day <= row['created_at'].astimezone(EASTERN).date(),
                     capture_state='scheduled' if day['state'] == 'scheduled' else 'awaiting_evidence')
        if compare:
            entry['comparison'] = sizing_comparison({m: latest_reports[r] for m, r in runs.items()},
                                                    F(edges[0]), variant, portfolio_rule=portfolio_rule)
            if entry['comparison'] is not None:
                comparison.update(entry['comparison'])
        if run_id:
            state = queue.read(db, run_id, include_history=False)
            report = (state or {}).get('report')
            entry.update(result_state=(state or {}).get('state','collecting'),
                         result_pending=(state or {}).get('pending',True), result_error=bool((state or {}).get('error')))
            document = (dict(report=latest_reports[run_id]) if run_id in latest_reports else
                        workspace._run(db,run_id)['payload'])
            source = document['report']
            if legacy_depth:
                entry['depth_analysis'] = paper_depth.summarize(source['games'], version=config['depth_policy'])
                entry['depth_followup_analysis'] = paper_depth.followup_summary(
                    [followups[receipt] for receipt in paper_depth.receipt_ids(source['games']) if receipt in followups])
                if in_window:
                    depth_games.extend(source['games'])
            entry['captures'] = dict(Counter(g['status'] for g in source['games']))
            usable_games = [game for game in source['games'] if game['status'] in paper_results.CAPTURED and
                            (not native_depth or paper_depth.usable_official_depth(game))]
            usable = len(usable_games)
            pending = sum(entry['captures'].get(s, 0) for s in ('pending', 'claimed'))
            if native_depth:
                entry['official_coverage'] = dict(tracked_games=len(source['games']), usable_games=usable,
                                                  zero_trade_games=sum(not game.get('tickets') for game in usable_games))
            if usable:
                complete = usable == len(source['games']) and all(
                    (game.get('coverage') or {}).get('incomplete') is False for game in source['games'])
                entry['capture_state'] = 'retained' if complete else 'partial'
                selections = select(source['portfolios']['all_venues']['tickets'], F(edges[0]), variant, portfolio_rule)
                selected = list(_selection_rows(selections, report, variant))
                entry['selection'] = _selection_summary(selected, odds_edges)
                if in_window:
                    selected_tickets.extend(selected)
                    selected_days += 1
            else:
                entry['capture_state'] = 'pending' if pending else 'missing'
            if not usable and not pending:
                entry['result_state'] = 'no_usable_capture'
            if report:
                entry['result_id'] = state['version']['id']
                if usable and (not pending or report['portfolios']['all_venues']['tickets']):
                    tickets = analysis_tickets(document, report)
                    if in_window:
                        all_tickets.extend(tickets)
                        versions.append(entry['result_id'])
                    entry['analysis'] = _window_analysis(tickets, edges, variant, inputs=entry['result_id'],
                                                         portfolio_rule=portfolio_rule)
                    if config['version'] != VERSION and not state['pending'] and not state['error']:
                        entry['result_state'] = paper_results.portfolio_status(report, variant)
        days.append(entry)
    value = dict(id=identity,config=config,variant=variant,mode=mode,available_modes=available_modes,days=days,
                as_of=now.isoformat(),
                selection=_selection_summary(selected_tickets, odds_edges) if selected_days else None,
                weekly=_window_analysis(all_tickets, edges, variant, inputs=versions,
                                        portfolio_rule=portfolio_rule) if versions else None,
                comparison=dict(comparison) if comparison else None,
                reported_days=len(versions),provider_requests=0,orders_submitted=0)
    if legacy_depth:
        value['depth_analysis'] = paper_depth.summarize(depth_games, version=config['depth_policy'])
        value['depth_followup_analysis'] = paper_depth.followup_summary(list(followups.values()))
    return value


def daily(db, identity, game_date, variant=None):
    game_date = workspace.game_day(game_date)
    primary = view(db, identity, variant, game_date=game_date)
    if not primary['days']:
        raise workspace.UnknownSelection('This game date is outside the saved experiment.')
    days = {primary['mode']: primary['days'][0]}
    for mode in primary['available_modes'][1:]:
        comparison = view(db, identity, primary['variant'], mode, game_date=game_date)
        days[mode] = comparison['days'][0]
    return dict(id=identity, config=primary['config'], variant=primary['variant'], date=game_date,
                modes=days, provider_requests=0, orders_submitted=0)


def _ledger_capture(game, *, native_depth, legacy_depth, selected, now):
    status = game['status']
    if status in ('cancelled', 'canceled'):
        return 'cancelled', game['reason'] or status
    if status == 'superseded_by_reschedule':
        return 'excluded', game['reason'] or status
    if status in ('pending', 'claimed') or (status == 'no_task' and game['starts_at']
                                           and stamp(game['starts_at']) > now):
        return 'pending', game['reason'] or status
    if status == 'refused':
        return 'refused', game['reason'] or status
    if status not in paper_results.CAPTURED:
        return 'missing', game['reason'] or status
    if native_depth and game['native_depth_status'] != 'official_depth_replayed':
        return 'missing', game['native_depth_status'] or 'official_depth_receipt_unavailable'
    if native_depth and not selected and not paper_depth.usable_official_depth(game):
        return 'partial', 'official_executable_depth_unavailable'
    if legacy_depth and not game['depth_receipt_id']:
        return 'missing', 'public_book_receipt_unavailable'
    if game['incomplete'] is True:
        return 'partial', game['coverage_reason'] or 'partial_capture'
    return ('traded' if selected else 'zero'), None


def _ledger_grade(ticket, publication):
    if publication is None:
        stake = F(ticket.get('cash_commitment_usd', ticket['stake_usd']))
        profit = ticket.get('expected_profit_exact_usd')
        publication = paper_results._money(dict(grade=dict(state='pending')),
            stake=stake, expected_profit=F(profit) if profit is not None else stake * F(ticket['ev']),
            return_=None, pnl=None)
    return dict(publication, game_id=ticket['game_id'])


def trades(db, identity, variant=None, mode=None, *, export=False, history=False):
    """Read selected trades and their published grades across current dated runs."""
    campaign = db.execute('''SELECT c.payload,r.cutoff_at,r.recorded_at retirement_recorded_at FROM public.paper_campaign c
        LEFT JOIN public.paper_campaign_retirement r ON r.campaign_id=c.id WHERE c.id=%s''', (identity,)).fetchone()
    if not campaign:
        raise workspace.UnknownSelection('Unknown scheduled experiment.')
    config = campaign['payload']
    depth_policy = config.get('depth_policy')
    legacy_depth = depth_policy in (paper_depth.VERSION, paper_depth.ALL_SPORTS_VERSION)
    native_depth = depth_policy == paper_depth.NATIVE_CAMPAIGN_POLICY
    available_modes = modes(config)
    if mode is not None and mode not in available_modes:
        raise workspace.SelectionError('Choose a sizing mode saved for this experiment.')
    if variant is not None and variant not in config['portfolios']:
        raise workspace.SelectionError('Choose a portfolio saved for this experiment.')
    primary = available_modes[0]
    mode, variant = mode or primary, variant or config['portfolios'][0]
    active_start = _reporting_window(identity).get('reporting_start_date') if not export and not history else None
    days = db.execute('''SELECT game_date,run_id FROM public.paper_campaign_day
        WHERE campaign_id=%s AND run_id IS NOT NULL AND (%s::date IS NULL OR game_date>=%s)''',
        (identity, active_start, active_start)).fetchall()
    if mode == primary:
        run_ids = [day['run_id'] for day in days]
    else:
        history = _history(db, identity)
        run_ids = [run for day in days if (run := _mode_runs(history.get(day['game_date'], []),
                                                          day['run_id'], primary).get(mode))]

    rows, depth_games, candidates, decisions, native_games, captures = [], [], [], [], [], []
    now = queue.utc()
    official_shadow, shadow_exports = None, {}
    selected = db.execute('''SELECT r.id,r.game_date,published.id result_id,
        r.payload#>ARRAY['report','portfolios',%s,'tickets'] frozen,
        published.payload#>ARRAY['portfolios',%s,'tickets'] graded,
        CASE WHEN %s THEN r.payload#>'{report,official_shadow_replay}' END official_shadow,
        d.payload->>'official_shadow_attachment'='true' AS shadow_attachment,
        CASE WHEN %s THEN d.payload#>'{policy,native_depth_refs}' END native_depth_refs,
        CASE WHEN %s THEN (SELECT jsonb_agg(jsonb_build_object('game_id',ticket->'game_id','venue',ticket->'venue'))
            FROM jsonb_array_elements(r.payload#>'{report,portfolios,all_venues,tickets}') ticket) END native_admitted,
        (SELECT jsonb_object_agg(game->>'game_id',jsonb_build_object(
            'title',game->'title','league',game->'league','status',game->'status','depth_comparison',game->'depth_comparison',
            'depth_receipt_id',game->'depth_receipt_id','depth_candidates',game->'depth_candidates',
            'depth_metrics',game->'depth_metrics','decision_mode',game->'decision_mode','reason',game->'reason',
            'native_depth_status',game->'native_depth_status','native_source_gaps',game->'native_source_gaps',
            'official_depth_usable',game->'official_depth_usable','tickets',game->'tickets',
            'native_retention_audit',game->'native_retention_audit','starts_at',game->'starts_at',
            'target_at',game->'target_at','incomplete',game#>'{coverage,incomplete}',
            'coverage_reason',game#>'{coverage,reason}'))
         FROM jsonb_array_elements(r.payload#>'{report,games}') game) games
        FROM public.research_workspace_run r
        JOIN public.research_workspace_definition d ON d.version=r.definition_version
        LEFT JOIN public.paper_result_job j ON j.run_id=r.id
        LEFT JOIN public.paper_result_report published ON published.run_id=r.id AND published.id=j.current_result_id
        WHERE r.id=ANY(%s) ORDER BY r.game_date DESC,r.id''', (variant, variant, export, export, native_depth, run_ids))
    fallback_league = 'NCAAB' if config.get('scope', mens_d1.SCOPE) == mens_d1.SCOPE else None
    for day in selected:
        graded = {ticket['id']:ticket for ticket in day['graded'] or ()}
        games = day['games'] or {}
        if not export:
            selected_games = {ticket['game_id'] for ticket in day['frozen'] or ()}
            cutoff = config.get('prospective_start_at')
            for game_id, game in games.items():
                cohort = game['decision_mode']
                if not cohort and cutoff and game['target_at']:
                    cohort = 'retained_replay' if stamp(game['target_at']) < stamp(cutoff) else 'prospective'
                state, reason = _ledger_capture(game, native_depth=native_depth, legacy_depth=legacy_depth,
                                                selected=game_id in selected_games, now=now)
                capture = dict(game_id=game_id, title=game['title'], state=state, reason=reason,
                               cohort=cohort or 'unspecified', game_date=str(day['game_date']), run_id=day['id'])
                if native_depth and state == 'partial' and game_id not in selected_games and paper_depth.usable_official_depth(game):
                    capture['zero_trade_evidence'] = True
                captures.append(capture)
        if native_depth:
            native_games.extend(paper_venue_coverage.game_rows(
                (dict(game, game_id=game_id) for game_id, game in games.items()),
                day['native_admitted'] or (), day['frozen'] or ()))
        if export and day['shadow_attachment']:
            if depth_policy == paper_depth.NATIVE_CAMPAIGN_POLICY:
                available = {game_id: workspace.official_shadow_url(day['id'], game_id)
                             for game_id, ref in (day['native_depth_refs'] or {}).items() if ref['shadow_id']}
                if available:
                    shadow_exports[day['id']] = available
            else:
                shadow_exports[day['id']] = workspace.official_shadow_url(day['id'], '{game_id}')
        if shadow := day['official_shadow']:
            if official_shadow is None:
                official_shadow = dict(shadow, decisions=[])
            official_shadow['decisions'].extend(dict(decision, run_id=day['id']) for decision in shadow['decisions'])
        if legacy_depth:
            for game_id, game in sorted(games.items(), key=lambda pair: pair[1]['title'] or pair[0]):
                depth_games.append(game)
                context = dict(game_id=game_id, game_title=game['title'], game_date=str(day['game_date']),
                               run_id=day['id'], depth_receipt_id=game.get('depth_receipt_id'))
                if game.get('decision_mode'):
                    context['decision_mode'] = game['decision_mode']
                if game.get('depth_comparison'):
                    decisions.append(dict(context, **game['depth_comparison']))
                candidates.extend(dict(candidate, **context) for candidate in (game.get('depth_candidates') or []))
        for ticket in day['frozen'] or ():
            grade = graded.get(ticket['id'])
            result_id = day['result_id'] if grade else None
            publication = _ledger_grade(ticket, grade)
            game = games.get(ticket['game_id'], {})
            entry = {key:ticket.get(key) for key in ('id', 'game_id', 'family', 'period', 'side', 'label', 'line',
                'venue', 'posted_odds', 'ev', 'probability', 'screen_ev')}
            if 'depth' in ticket:
                entry['depth'] = ticket['depth']
            entry.update({key:publication.get(key) for key in ('stake_usd', 'stake_exact_usd',
                'expected_profit_usd', 'expected_profit_exact_usd', 'return_usd', 'return_exact_usd',
                'pnl_usd', 'pnl_exact_usd')})
            if game.get('decision_mode'):
                entry['decision_mode'] = game['decision_mode']
            rows.append(dict(entry, grade=dict(state=publication['grade']['state']),
                game_title=game.get('title') or ticket.get('title'), league=game.get('league') or fallback_league,
                game_date=str(day['game_date']), run_id=day['id'], result_id=result_id))
    value = dict(id=identity, mode=mode, variant=variant, trades=rows, summary=paper_results._summary(rows),
                provider_requests=0, orders_submitted=0, **_retirement_fields(campaign))
    if not export:
        capture_cohorts = {(game['run_id'], game['game_id']): game['cohort'] for game in captures}
        by_cohort = {}
        for trade in rows:
            trade['capture_cohort'] = capture_cohorts.get((trade['run_id'], trade['game_id']), 'unspecified')
            by_cohort.setdefault(trade['capture_cohort'], []).append(trade)
        counts = Counter((game['cohort'], game['state']) for game in captures)
        value['cohorts'] = {cohort: dict(summary=paper_results._summary(by_cohort.get(cohort, [])),
            capture_counts={state: total for (key, state), total in counts.items() if key == cohort})
            for cohort in sorted({game['cohort'] for game in captures} | by_cohort.keys())}
        value['capture_counts'] = dict(Counter(game['state'] for game in captures))
        value['capture_details'] = sorted((game for game in captures if game['state'] != 'traded'),
            key=lambda game: (game['game_date'], game['title'] or game['game_id']), reverse=True)
    if native_depth:
        value['venue_coverage'] = paper_venue_coverage.summarize(native_games)
    if legacy_depth:
        from app.storage import experiment_depth

        depth_ids = paper_depth.receipt_ids(depth_games)
        followups = experiment_depth.followups(db, depth_ids)
        value.update(depth_analysis=paper_depth.summarize(depth_games, version=config['depth_policy']), depth_candidates=candidates,
                     depth_decisions=decisions)
        value['depth_followup_analysis'] = paper_depth.followup_summary(list(followups.values()))
        if export:
            value['depth_receipts'] = experiment_depth.read_ids(db, depth_ids)
            value['depth_followups'] = followups
    if depth_policy:
        value.update({key: config[key] for key in ('prospective_start_at', 'retained_replay_start_at') if key in config})
        if export:
            if official_shadow:
                value['official_shadow_replay'] = official_shadow
            if shadow_exports:
                value['official_shadow_exports'] = shadow_exports
            value['evidence_sha256'] = hashed(value)
    return value


def index(db, *, active_only=False):
    campaigns = [dict(id=r['id'], **r['payload'], **_retirement_fields(r), **_reporting_window(r['id']))
                 for r in db.execute('''
        SELECT c.id,c.payload,r.cutoff_at,r.recorded_at retirement_recorded_at FROM public.paper_campaign c
        LEFT JOIN public.paper_campaign_retirement r ON r.campaign_id=c.id ORDER BY c.created_at DESC,c.id''')]
    if not active_only:
        return campaigns
    now = queue.utc()
    return [campaign for campaign in _discovery(campaigns, now)['campaigns'] if not _retired(campaign, now)]


def discovery(db):
    return _discovery(index(db), queue.utc())


def _retired(campaign, now):
    retirement = campaign.get('retirement')
    return retirement is not None and stamp(retirement['cutoff_at']) <= now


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
