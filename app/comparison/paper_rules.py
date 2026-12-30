"""Prospective Markets reviewer triggers. No authority to start a reader or change its budget."""
from datetime import timedelta
from fractions import Fraction

from app.collection.native_trading_identity import SPORT
from app.storage.store import stamp
from . import main_first, net_win


def _minutes(duration):
    return duration // timedelta(minutes=1)


RISK = Fraction(10)
OPTIONS = dict(sports=tuple(sorted(set(SPORT.values()))), leagues=tuple(SPORT),
               venues=tuple(sorted(net_win.VENUES)), markets=('moneyline', 'spread', 'total'),
               roles=tuple(main_first.OPEN))
DEFAULTS = dict(sports=[], leagues=[], venues=list(OPTIONS['venues']), markets=list(OPTIONS['markets']),
                roles=list(OPTIONS['roles']), main_minutes=_minutes(main_first.OPEN['main']),
                alternate_minutes=_minutes(main_first.OPEN['alternate']), stop_minutes=_minutes(main_first.CLOSE),
                minimum_ev_bps=int(net_win.MINIMUM_EV * 10000), min_odds=-300, max_odds=300,
                risk_cents=int(RISK * 100), minimum_quantity=0, priority='main_first')


def validate(draft):
    """Require a complete document. Never turn an omitted filter into a broader scope."""
    if not isinstance(draft, dict) or draft.keys() != DEFAULTS.keys():
        raise ValueError('Supply exactly the supported paper trading settings.')
    result = draft.copy()
    for name, options in OPTIONS.items():
        values = draft[name]
        if (not isinstance(values, list) or len(values) > len(options)
                or not values and name not in ('sports', 'leagues')
                or any(v not in options for v in values) or len(set(values)) != len(values)):
            raise ValueError(f'Choose valid, distinct {name}.')
        result[name] = [v for v in options if v in values]
    if result['sports'] and any(SPORT[k] not in result['sports'] for k in result['leagues']):
        raise ValueError('Every selected league must belong to a selected sport.')
    if result['markets'] == ['moneyline'] and result['roles'] == ['alternate']:
        raise ValueError('Moneylines require main lines.')
    if result['priority'] not in ('main_first', 'highest_ev'):
        raise ValueError('Choose main first or highest EV.')
    if any(type(result[k]) is not int for k, v in DEFAULTS.items() if type(v) is int):
        raise ValueError('Use whole minutes, basis points, American odds, cents and contracts.')
    if not _minutes(main_first.CLOSE) <= result['stop_minutes'] < result['alternate_minutes'] <= result['main_minutes'] <= 1440:
        raise ValueError('Close at least 5 minutes before start. Alternate opening must precede close and cannot precede main opening. Maximum 24 hours.')
    low, high = result['min_odds'], result['max_odds']
    if not -300 <= low <= high <= 300 or any(-100 <= n < 100 for n in (low, high)):
        raise ValueError('Order American odds from −300 to −101 or +100 to +300. Use +100 for even money.')
    if not 1 <= result['minimum_ev_bps'] <= 10000:
        raise ValueError('Choose an EV from 0.01% to 100.00%.')
    if not 1 <= result['risk_cents'] <= DEFAULTS['risk_cents']:
        raise ValueError('Choose all-in risk from $0.01 to $10.00.')
    if not 0 <= result['minimum_quantity'] <= 1000000:
        raise ValueError('Choose 0 to 1,000,000 contracts at the best price.')
    return result


def window(remaining, role, rules):
    if rules is None:
        return main_first.window(remaining, role)
    if remaining <= timedelta(minutes=rules['stop_minutes']):
        return 'purchase_closed'
    if role not in main_first.OPEN:
        return 'classification_missing'
    if remaining > timedelta(minutes=rules[role + '_minutes']):
        return role + '_not_open'
    return None


def screen(original, rules, at):
    row, link = original['row'], original['game_link']
    role = original['classification']['role']
    if row['period'] != 'full_game':
        return 'period_unsupported'
    for field, value in (('sports', SPORT.get(row['league'])), ('leagues', row['league']),
                         ('venues', row['venue']), ('markets', row['family']), ('roles', role)):
        if not value or rules[field] and value not in rules[field]:
            return field + '_excluded'
    return window(min(stamp(link['sgo_start']), stamp(link['native_start'])) - at, role, rules)


def minimum_ev(rules):
    return net_win.MINIMUM_EV if rules is None else Fraction(rules['minimum_ev_bps'], 10000)


def risk(rules):
    return RISK if rules is None else Fraction(rules['risk_cents'], 100)
