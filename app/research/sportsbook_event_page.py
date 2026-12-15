"""Read exact game identity and main odds from reviewed public sportsbook pages."""

import json
from html.parser import HTMLParser
import re
from urllib.parse import urlsplit
from uuid import UUID

from app.normalization.mens_d1_membership import load_membership
from app.normalization.registry import Registry
from app.storage.store import stamp


LABELS = {
    'fanduel': {
        'spread': ('Spread', 'Puck Line', 'Run Line'),
        'moneyline': ('Moneyline',),
        'total': ('Total Points', 'Total', 'Total Goals', 'Total Runs'),
    },
    'caesars': {
        'spread': ('Spread', 'Puck Line', 'Run Line'),
        'moneyline': ('Money', 'Moneyline'),
        'total': ('Total', 'Total Points', 'Total Goals', 'Total Runs'),
    },
    'draftkings': {
        'spread': ('Spread', 'Puck Line', 'Run Line'),
        'moneyline': ('Moneyline',),
        'total': ('Total',),
    },
}


class EventPage(HTMLParser):
    """Collect JSON-LD and enabled controls with sportsbook odds labels."""

    def __init__(self, html):
        super().__init__()
        self.event_data = []
        self.odds_labels = []
        self._script = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'script' and attrs.get('type') == 'application/ld+json':
            self._script = []
        label = attrs.get('aria-label')
        if (label and (tag == 'button' or attrs.get('role') == 'button')
                and 'disabled' not in attrs and attrs.get('aria-disabled') != 'true'
                and attrs.get('aria-hidden') != 'true'):
            self.odds_labels.append(label)

    def handle_data(self, data):
        if self._script is not None:
            self._script.append(data)

    def handle_endtag(self, tag):
        if tag == 'script' and self._script is not None:
            try:
                value = json.loads(''.join(self._script))
            except ValueError:
                value = None
            if isinstance(value, dict) and value.get('@type') == 'SportsEvent':
                self.event_data.append(value)
            self._script = None


def _caesars_event(url):
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.netloc != 'sportsbook.caesars.com':
        return None
    # Caesars links in the reference feed use /us/{state}/bet/{sport}/{eventId}/{slug}.
    # The sportsbook now redirects them to /sport/{sport}/event/{eventId}.
    path = parsed.path.strip('/').split('/')
    if len(path) == 6 and path[0] == 'us' and path[2] == 'bet':
        sport, event = path[3:5]
    elif len(path) == 4 and path[0] == 'sport' and path[2] == 'event':
        sport, event = path[1], path[3]
    else:
        return None
    try:
        return sport, UUID(event)
    except ValueError:
        return None


def _draftkings_event(url):
    parsed = urlsplit(url or '')
    if parsed.scheme == 'https' and parsed.netloc == 'sportsbook.draftkings.com':
        match = re.fullmatch(r'/event/(?:[^/]+/)?(\d+)/?', parsed.path)
        if match:
            return match[1]
    return None


def same_event_url(book, linked, rendered):
    if book == 'caesars':
        linked_id = _caesars_event(linked or '')
        return linked_id is not None and linked_id == _caesars_event(rendered or '')
    if book == 'draftkings':
        linked_id = _draftkings_event(linked)
        return linked_id is not None and linked_id == _draftkings_event(rendered)
    return bool(linked and rendered == linked)


def public_event_request(book, url):
    """Keep the linked event ID when requesting Caesars' reviewed canonical page."""
    if book == 'caesars' and (identity := _caesars_event(url)):
        sport, event_id = identity
        return {'url': f'https://sportsbook.caesars.com/sport/{sport}/event/{event_id}', 'waitFor': 1500}
    return {'url': url}


def _team(value):
    return ' '.join(value.casefold().split())


def _same_team(named, observed, membership=None):
    # A book can omit the mascot on a linked event (Seattle / Seattle Redhawks).
    # This check corroborates the existing native event link and keeps roles ordered.
    left, right = _team(named), _team(observed)
    if membership is not None:
        known = membership.lookup(name=named)['canonical_id']
        shown = membership.lookup(name=observed)['canonical_id']
        if known and shown:
            return known == shown
    return bool(left and right and (left == right or left.startswith(right + ' ') or right.startswith(left + ' ')))


def _college_membership(decision, kickoff):
    return load_membership(kickoff.date()) if decision.get('league') == 'NCAAB' else None


def _fanduel_parts(label, family):
    if not label.endswith(' Odds'):
        return None
    parts = label.removesuffix(' Odds').replace('−', '-').split(', ')
    if parts[0] not in LABELS['fanduel'][family]:
        return None
    expected = {'moneyline': 3, 'spread': 4, 'total': 5}[family]
    if len(parts) != expected:
        raise ValueError('sportsbook_pair_unverified')
    if family == 'total':
        side, line = parts[3].split()
        if side.casefold() != parts[2].casefold() or side not in ('Over', 'Under'):
            raise ValueError('sportsbook_pair_unverified')
        return parts[1], side.casefold(), line, parts[-1]
    return parts[1], None, parts[2] if family == 'spread' else None, parts[-1]


def _caesars_parts(label, family):
    parts = label.replace('−', '-').split(', ')
    if len(parts) != 3 or parts[1] not in LABELS['caesars'][family]:
        return None
    match = re.fullmatch(r'odds at ([+-]\d+)(?: with a ([+-]?\d+(?:\.\d+)?) (line|over|under))?', parts[2])
    if not match:
        raise ValueError('sportsbook_pair_unverified')
    price, line, side = match.groups()
    if (family == 'moneyline' and line is not None or family == 'spread' and side != 'line'
            or family == 'total' and side not in ('over', 'under')):
        raise ValueError('sportsbook_pair_unverified')
    return parts[0], side if family == 'total' else None, line, price


class DraftKingsPage(HTMLParser):
    """The main market board publishes two ordered cells for each column."""

    CELL_FIELDS = {'button-title-market-board', 'button-points-market-board', 'button-odds-market-board'}

    def __init__(self, html, event_id):
        super().__init__()
        self.event_prefix = f'component-builder-market-button-{event_id}-'
        self.states, self.columns, self.teams, self.buttons = [], [], [], []
        self._depth = 0
        self._board = None
        self._label = None
        self._cell = None
        self._field = None
        self._script = False
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        marker = attrs.get('data-testid', '')
        if tag == 'script':
            self._script = True
        if tag == 'div':
            self._depth += 1
            if 'cb-static-parlay__wrapper' in attrs.get('class', '').split():
                self._board = self._depth
            if self._board and marker in ('market-label', 'label-parlay'):
                self._label = self._depth, marker, []
        if (self._board and tag == 'button' and marker.startswith(self.event_prefix)
                and 'disabled' not in attrs and attrs.get('aria-disabled') != 'true'):
            self._cell = {}
        if self._cell is not None and tag == 'span' and marker in self.CELL_FIELDS:
            self._field = marker
            self._cell[marker] = ''

    def handle_data(self, data):
        if self._script and data.lstrip().startswith('window.__INITIAL_STATE__ ='):
            self.states.append(json.JSONDecoder().raw_decode(data.split('=', 1)[1].lstrip())[0])
        if self._label is not None:
            self._label[2].append(data)
        if self._field is not None:
            self._cell[self._field] += data

    def handle_endtag(self, tag):
        if tag == 'script':
            self._script = False
        if tag == 'div':
            if self._label is not None and self._label[0] == self._depth:
                _, marker, parts = self._label
                (self.columns if marker == 'market-label' else self.teams).append(' '.join(''.join(parts).split()))
                self._label = None
            if self._depth == self._board:
                self._board = None
            self._depth -= 1
        if tag == 'span':
            self._field = None
        if tag == 'button' and self._cell is not None:
            self.buttons.append(self._cell)
            self._cell = None
            self._field = None


def _draftkings(decision, rendered, html):
    event_id = _draftkings_event(decision['reference']['url'])
    if not event_id or _draftkings_event(rendered) != event_id:
        raise ValueError('sportsbook_contract_unverified')
    page = DraftKingsPage(html, event_id)
    if len(page.states) != 1:
        raise ValueError('sportsbook_page_identity_ambiguous')
    event = page.states[0]['pageData'][event_id]['data']
    if event['eventStatus'] != 'NOT_STARTED':
        raise ValueError('sportsbook_market_closed')
    kickoff = stamp(event['startEventDate'])
    membership = _college_membership(decision, kickoff)
    participants = {p['venueRole'].casefold(): p for p in event['participants']}
    teams = {side: p['name'] for side, p in participants.items()}
    if teams.keys() != {'away', 'home'} or len(page.teams) != 2:
        raise ValueError('sportsbook_contract_unverified')
    roles = [next((side for side, name in teams.items() if _same_team(name, label, membership)), None)
             for label in page.teams]
    if set(roles) != teams.keys() or any(
            not _draftkings_team(decision[side], p, decision.get('league'), membership)
            for side, p in participants.items()):
        raise ValueError('sportsbook_contract_unverified')
    family = decision['market']['family']
    columns = [i for i, label in enumerate(page.columns) if label in LABELS['draftkings'][family]]
    if len(page.columns) != 3 or len(page.buttons) != 6 or len(columns) != 1:
        raise ValueError('sportsbook_pair_unverified')
    col = columns[0]
    prices = []
    for side, cell in zip(roles, page.buttons[col::3], strict=True):
        line = cell.get('button-points-market-board')
        total = cell.get('button-title-market-board', '').strip().casefold()
        if family == 'total':
            side = {'o': 'over', 'u': 'under'}.get(total)
        if not side or (family == 'moneyline') != (line is None):
            raise ValueError('sportsbook_pair_unverified')
        prices.append(dict(side=side, price_american=cell['button-odds-market-board'].strip(),
                           line=line.strip() if line else None))
    expected = {'over', 'under'} if family == 'total' else {'home', 'away'}
    if {price['side'] for price in prices} != expected:
        raise ValueError('sportsbook_pair_unverified')
    return kickoff.isoformat(), teams, prices


def _draftkings_team(expected, participant, league, membership):
    if _same_team(expected, participant['name'], membership):
        return True
    short = participant.get('metadata', {}).get('shortName')
    if not short or not league:
        return False
    registry = Registry.current()
    resolved = registry.resolve('team', expected, league=league).canonical_id
    return resolved is not None and resolved == registry.resolve('team', short, league=league).canonical_id


def extract(decision, rendered_url, html):
    """Identify two full-game main selections without mixing events or sides."""
    book, family = decision['reference']['book'], decision['market']['family']
    if book == 'draftkings':
        return _draftkings(decision, rendered_url, html)
    linked = decision['reference']['url']
    page = EventPage(html)
    if len(page.event_data) != 1 or not same_event_url(book, linked, rendered_url):
        raise ValueError('sportsbook_page_identity_ambiguous')
    event = page.event_data[0]
    if not same_event_url(book, linked, event.get('url')):
        raise ValueError('sportsbook_contract_unverified')
    if str(event.get('eventStatus', '')).rsplit('/', 1)[-1] in {
            'EventCancelled', 'EventPostponed', 'EventRescheduled', 'EventMovedOnline', 'EventCompleted'}:
        raise ValueError('sportsbook_market_closed')
    kickoff = stamp(event['startDate'])
    membership = _college_membership(decision, kickoff)
    source_teams = {side: event[f'{side}Team']['name'] for side in ('away', 'home')}
    if any(not _same_team(decision[side], name, membership) for side, name in source_teams.items()):
        raise ValueError('sportsbook_contract_unverified')
    extract_parts = _fanduel_parts if book == 'fanduel' else _caesars_parts
    selections = {}
    for label in page.odds_labels:
        parts = extract_parts(label, family)
        if not parts:
            continue
        name, total_side, line, price = parts
        team_roles = [side for side, team in source_teams.items() if _same_team(team, name, membership)]
        if len(team_roles) != 1:
            raise ValueError('sportsbook_pair_unverified')
        side = total_side or team_roles[0]
        if side in selections:
            raise ValueError('sportsbook_pair_unverified')
        selections[side] = dict(side=side, line=line, price_american=price)
    intended = {'over', 'under'} if family == 'total' else {'away', 'home'}
    if selections.keys() != intended:
        raise ValueError('sportsbook_pair_unverified')
    return kickoff.isoformat(), source_teams, list(selections.values())
