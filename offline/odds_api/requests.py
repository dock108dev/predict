"""Historical Odds API request manifests for fixture replay."""
from copy import deepcopy

from app.collection.current_aggregate_policy import MARKET_FAMILIES, POLICY
from app.collection.current_policy import DEFAULT, aggregate_scope, live_enabled


def odds_api_cutoff(at):
    from datetime import timedelta, timezone
    from app.storage.store import stamp

    at = stamp(at).astimezone(timezone.utc)
    whole_second = at.replace(microsecond=0)
    if at.microsecond:
        whole_second += timedelta(seconds=1)
    return whole_second.strftime('%Y-%m-%dT%H:%M:%SZ')


def aggregate_markets(config):
    families=config.get('families',DEFAULT['families'])
    if not isinstance(families,list) or not families or len(set(families))!=len(families) or set(families)-set(MARKET_FAMILIES.values()):
        raise ValueError('Exact aggregate market families required')
    return tuple(market for market, family in MARKET_FAMILIES.items() if family in families)


def aggregate_requests(config, sports=None, *, at=None):
    """Exact configured requests shared by scheduled and explicit refresh work."""
    from app.reference.product import SPORT_KEYS
    configured=aggregate_scope(config)
    selected=configured if sports is None else sports
    if (not isinstance(selected,list) or not selected or len(set(selected))!=len(selected)
            or set(selected)-set(configured)):
        raise ValueError('aggregate_scope_not_configured')
    params=dict(bookmakers=','.join(POLICY.bookmakers),
        markets=','.join(aggregate_markets(config)),oddsFormat='decimal',dateFormat='iso')
    if at is not None and not live_enabled(config):
        params['commenceTimeFrom'] = odds_api_cutoff(at)
    return [dict(path='/v4/sports/'+SPORT_KEYS[sport]+'/odds',params=deepcopy(params))
            for sport in selected]
