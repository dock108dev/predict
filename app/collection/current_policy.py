"""Versioned running-app operation; separate from sealed finite policies."""
from copy import deepcopy
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import stat

ROOT = Path(__file__).resolve().parents[2]
VERSION = 'predict-native-current-1'
GRANT = 'predict-standing-native-20261002'
MIB = 1024 * 1024
CONFIG_MAX_BYTES = 8192
APP_RUNNING_DURATION = 31536000  # Existing configuration sentinel for process lifetime.
SPORTS = ['NFL', 'NCAAF', 'NBA', 'NCAAB', 'MLB', 'NHL']
DEFAULT = dict(schema=VERSION, authority=GRANT, enabled=True, aggregate_enabled=True, aggregate_provider='disabled',
    sports=['NFL'], aggregate_sports=[], native_sports=[], native_families=[],
    families=['moneyline', 'spread', 'total'], duration_seconds=APP_RUNNING_DURATION,
    rediscovery_seconds=120, markets_per_source=20, events_per_source=24,
    requests_per_source=10000, connections_per_source=240,
    source_bytes=256*MIB, rss_bytes=768*MIB, cleanup_seconds=5,
    backoff_seconds=[2, 5, 15, 30, 60], reconnect_failures=5,
    ingress_records=16000, ingress_bytes=8*MIB, issue_records=200,
    issue_bytes=MIB, discovery_pages=36)
OPTIONAL_FLAGS = ('experiment_capture_enabled', 'direct_novig_enabled', 'direct_kalshi_enabled', 'direct_polymarket_us_enabled', 'live_enabled')
AGGREGATE_PROVIDERS = ('disabled', 'the_odds_api', 'sportsgameodds')

RETIRED_ODDS_SOURCE = 'the_odds_api'
RETIRED_ODDS_REASON = 'The Odds API is retired. Retained prices and accounting remain available.'
PAUSABLE_SOURCES = ('kalshi', 'polymarket_us', 'novig', 'sportsgameodds')


class PregameWindowClosed(Exception):
    """A scheduled request reached kickoff before dispatch."""


def load_operating_mode():
    """Latch the shared operator choice for this supervisor and its children."""
    marker = ROOT / '.local/novig-ev-only'
    try:
        mode = marker.lstat().st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISREG(mode) or marker.read_bytes() != b'novig-ev-only-v1\n':
        raise ValueError('Invalid Novig operating marker')
    os.environ['PREDICT_NOVIG_ONLY'] = '1'


def novig_only():
    return os.environ.get('PREDICT_NOVIG_ONLY') == '1'


def aggregate_provider(config):
    """Resolve active sportsbook authority for current readers and collectors."""
    config = config or {}
    if config.get('aggregate_enabled', True) and config.get('aggregate_provider') == 'sportsgameodds':
        return 'sportsgameodds'
    return DEFAULT['aggregate_provider']


def source_paused(venue, paused_sources):
    """Carry forward the persisted legacy Novig pause without rewriting controls."""
    return venue in paused_sources or (venue == 'novig' and RETIRED_ODDS_SOURCE in paused_sources)


def price_routes(config):
    return dict(novig='sportsgameodds', prophetx='sportsgameodds',
                kalshi='kalshi' if config.get('direct_kalshi_enabled', True) else 'sportsgameodds',
                polymarket_us='polymarket_us')


def validate(value):
    if isinstance(value,dict):
        value=dict(value)
        value.setdefault('aggregate_provider', DEFAULT['aggregate_provider'])
        for key in ('aggregate_sports','native_sports','native_families'):
            value.setdefault(key,[])
    if not isinstance(value, dict) or set(value) - set(OPTIONAL_FLAGS) != set(DEFAULT):
        raise ValueError('Exact native operational configuration required')
    if any(type(value[key]) is not bool for key in OPTIONAL_FLAGS if key in value):
        raise ValueError('Invalid optional source setting')
    if value['schema'] != VERSION or value['authority'] != GRANT or any(type(value[k]) is not bool for k in ('enabled','aggregate_enabled')):
        raise ValueError('Native operational authority/schema conflict')
    if value['aggregate_provider'] not in AGGREGATE_PROVIDERS:
        raise ValueError('Unsupported aggregate provider')
    for k in ('sports', 'families'):
        allowed=SPORTS if k=='sports' else DEFAULT[k]
        if not isinstance(value[k], list) or not value[k] or len(set(value[k])) != len(value[k]) or set(value[k])-set(allowed):
            raise ValueError('Unsupported native acquisition scope')
    scope=value['aggregate_sports']
    if not isinstance(scope,list) or len(set(scope))!=len(scope) or set(scope)-set(SPORTS):
        raise ValueError('Unsupported aggregate acquisition scope')
    for key,allowed in (('native_sports',SPORTS),('native_families',DEFAULT['families'])):
        scope=value[key]
        if not isinstance(scope,list) or len(set(scope))!=len(scope) or set(scope)-set(allowed):
            raise ValueError('Unsupported independent native acquisition scope')
    if value['backoff_seconds'] != DEFAULT['backoff_seconds']:
        raise ValueError('Exact native backoff policy required')
    for k, ceiling in DEFAULT.items():
        if type(ceiling) is int and (type(value[k]) is not int or value[k] < 1):
            raise ValueError('Native operational resource ceiling exceeded')
    if value['rediscovery_seconds'] < 60:
        raise ValueError('Native rediscovery must be at least 60 seconds')
    return deepcopy(value)


def aggregate_scope(config):
    return list(config.get('aggregate_sports') or config['sports'])


def native_scope(config):
    """Explicit native scope, with the unchanged legacy fallback when absent."""
    return list(config.get('native_sports') or config['sports'])


def native_markets(config):
    return list(config.get('native_families') or config['families'])


def live_enabled(config):
    """Only an explicit opt-in enables in-play collection and reads."""
    return not novig_only() and (config or {}).get('live_enabled') is True


class ConfigurationFileError(ValueError):
    """The selected path cannot supply configuration bytes safely."""


def load(path=None):
    selected = Path(path) if path is not None else ROOT / '.local/predict-current-config.json'
    if path is None:
        # A missing optional file selects defaults without opening private state.
        try:
            selected.lstat()
        except FileNotFoundError:
            return validate(DEFAULT)
    try:
        fd = os.open(selected, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if path is not None:
            raise FileNotFoundError('Explicit current configuration file does not exist') from None
        return validate(DEFAULT)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise ConfigurationFileError('Select the actual configuration JSON file instead of a symbolic link.') from None
        raise
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ConfigurationFileError('Select a regular configuration JSON file.')
        data = bytearray()
        while len(data) <= CONFIG_MAX_BYTES:
            chunk = os.read(fd, CONFIG_MAX_BYTES + 1 - len(data))
            if not chunk:
                break
            data.extend(chunk)
    finally:
        os.close(fd)
    if len(data) > CONFIG_MAX_BYTES:
        raise ConfigurationFileError(f'Configuration JSON exceeds {CONFIG_MAX_BYTES:,} bytes. Shorten the file and try again.')
    return validate(json.loads(data.decode('utf-8')))


def candidate():
    # Canonical JSON ordering keeps source identity consistent across callers.
    manifest = {str(p.relative_to(ROOT)): sha256(p.read_bytes()).hexdigest()
                for p in sorted((ROOT/'app').rglob('*')) if p.is_file()
                and '__pycache__' not in p.parts and p.suffix in {'.py','.json','.js','.html','.css'}
                # Reader-only presentation cannot change transport, accounting,
                # configuration or financial evidence. Those remain attested.
                and not (p.is_relative_to(ROOT/'app/dashboard/opportunity_static')
                         and p.suffix in {'.js','.html','.css'})}
    return sha256(json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()).hexdigest(), manifest


def consume(directory, runtime, config, digest):
    """Small immutable attempt identity before credentials or dispatch; no quotes."""
    from datetime import datetime, timezone
    from .current_storage_policy import require_disk_space
    from .venue_access import ENDPOINTS
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    value = dict(schema=VERSION, authority=GRANT, runtime_id=runtime, attempt_id=runtime,
        candidate_digest=digest, at=datetime.now(timezone.utc).isoformat(),
        endpoints=ENDPOINTS, config=config, consumed=True, odds_api_requests=0,
        grant='Owner approves necessary live-data attempts and retries; bounded native and shared aggregate read-only scope',
        aggregate_policy=dict(provider=config['aggregate_provider'], scope=aggregate_scope(config),
            status=('awaiting_account_and_integration' if config['aggregate_enabled'] and config['aggregate_provider']=='sportsgameodds'
                    else 'retired' if config['aggregate_provider']==RETIRED_ODDS_SOURCE else 'disabled')))
    import os
    # Standing operation can accumulate startup receipts indefinitely. Keep
    # every prior receipt and apply the disk floor to this append only. Provider
    # quotas and dispatch attempts are recorded and guarded separately.
    body = json.dumps(value, sort_keys=True).encode()
    require_disk_space(directory, len(body))
    fd = os.open(directory/('attempt-'+runtime+'.json'), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(body)
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return value
