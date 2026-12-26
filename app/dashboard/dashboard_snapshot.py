"""Select Dashboard pages from one committed, already valued worktable."""

from bisect import bisect_right
from datetime import timedelta
from fractions import Fraction
from collections import Counter, defaultdict
from heapq import merge
from itertools import chain, islice
from operator import itemgetter
import re

from app.comparison import net_win
from app.storage.current_pregame_depth import unknown
from app.storage.native_trading_eligibility import (
    BOOK_CONFIRMATION_EXPIRED as BOOK_EXPIRED, BOOK_GAP, in_odds_range, supports_stake,
)
from app.storage.native_trading_projection import stored_calculation
from app.storage.native_trading_quote import expiry_reason
from app.storage.native_trading_schedule import schedule_display, schedule_matches
from app.storage.native_trading_values import DASHBOARD_MIN_DEPTH_USD, DASHBOARD_ODDS_MIN, DASHBOARD_ODDS_MAX, dashboard_price
from app.storage.store import hashed, stamp
from .comparison_coverage import comparison_gap


def _search(value, title, *identities):
    if not value or any(value in (text or '').casefold() for text in (title, *identities)):
        return True
    sides = re.split(r'\s+(?:at|@)\s+', value)
    teams = (title or '').casefold().split(' at ', 1)
    return len(sides) == len(teams) == 2 and all(team.startswith(side) for team, side in zip(teams, sides))


def _bet(row):
    return row.get('ranked_bet_id') or row.get('bet_id') or row['id']


def _closes_at(row, kickoff, member):
    # Either the native member or its linked game can end pregame eligibility.
    source = stamp(row['source_start']) if row.get('source_start') else None
    lifecycle = (stamp(row['eligible_until']) if row.get('eligible_until_reason') == 'market_lifecycle'
                 and row.get('eligible_until') else None)
    return min(filter(None, (kickoff, member, source, lifecycle)), default=None)


class _Block:
    """Retain a single filtered result for a bounded set of complete bets."""

    def __init__(self, groups):
        self.groups = groups
        self.bets = {_bet(group[0][0]) for group in groups}
        self.offers = set()
        expiries, kickoffs = set(), set()
        for row, kickoff, _, _, book, reference in chain.from_iterable(groups):
            self.offers.add(row['id'])
            if kickoff:
                kickoffs.add(kickoff)
            if row['_closes_at']:
                kickoffs.add(row['_closes_at'])
            if book:
                expiries.add(book)
            if reference:
                expiries.add(reference)
        self.expiries, self.kickoffs = sorted(expiries), sorted(kickoffs)
        self.patch = self.cache = None

    def replace(self, checked, pending):
        removed = self.offers.intersection(checked)
        changes = {key: pending[key] for key in self.bets.intersection(pending.keys())}
        if not (removed or changes):
            return self
        if self.patch is None or self.patch[:2] != (removed, changes):
            groups, used = [], []
            for group in self.groups:
                kept = [item for item in group if item[0]['id'] not in removed]
                if kept:
                    key = _bet(kept[0][0])
                    if key in changes:
                        kept.extend(changes[key])
                        used.append(key)
                    groups.append(kept)
            self.patch = removed, changes, used, _Block(groups)
        # Fully replaced bets follow the overlay's order after retained bets.
        for key in self.patch[2]:
            pending.pop(key)
        return self.patch[3]


def _blocks(groups):
    # Bound invalidation by quote count. A bet with many alternative venue
    # quotes stays intact because we choose the best side before pagination.
    blocks, part, size = [], [], 0
    for group in groups:
        if part and size + len(group) > 128:
            blocks.append(_Block(part))
            part, size = [], 0
        part.append(group)
        size += len(group)
    if part:
        blocks.append(_Block(part))
    return blocks


class DashboardSnapshot:
    def __init__(self, packet):
        self.packet = packet
        self.at = stamp(packet['read_at'])
        self.stake = Fraction((packet.get('filters') or {}).get('min_depth_usd', DASHBOARD_MIN_DEPTH_USD))
        refresh_ids = packet.pop('novig_refresh_ids', None)
        self.novig_generations = packet.pop('novig_generations', {})
        self.novig_reads = None if refresh_ids is None else dict.fromkeys(refresh_ids, self.at)
        self.groups = []
        for group in packet.pop('rows'):
            other = group.pop('other_quotes', ())
            self.groups.append([self._quote(row) for row in (group, *other)])
        self.blocks = _blocks(self.groups)
        # The publisher groups by bet and occurrence. Saved projections can
        # have split groups. Normalize those once when merging live quotes.
        self._overlay_blocks = None
        self.schedule = [(stamp(game['kickoff']), game) for game in packet.pop('scheduled_games', ())]
        self._index_times()
        for key in ('positive_offers', 'schedule_only', 'tracked_offers', 'ranked_offers'):
            packet.pop(key, None)

    def _index_times(self):
        self.kickoffs = sorted({start for block in self.blocks for start in block.kickoffs}
                               | {start for start, _ in self.schedule})
        self.quote_expiries = sorted({deadline for block in self.blocks for deadline in block.expiries})

    def _quotes(self):
        return chain.from_iterable(self.groups)

    def expired_novig_generations(self):
        """Only reuse actual Production observations beyond their own deadline."""
        if not self.novig_generations:
            return {}
        expired = {}
        for row, _, _, _, deadline, _ in self._quotes():
            if deadline and deadline <= self.at and row['id'] in self.novig_generations:
                expired[row['id']] = self.novig_generations[row['id']]
        return expired

    @staticmethod
    def _group_quotes(quotes):
        groups = defaultdict(list)
        for item in quotes:
            row = item[0]
            groups[_bet(row)].append(item)
        return list(groups.values())

    def retain_novig(self, previous, *, keep_removals_since):
        if (self.novig_reads is None or previous.novig_reads is None
                or self.packet.get('fee_mode') != previous.packet.get('fee_mode')):
            return
        retained = [item for item in previous._quotes() if item[1] and item[1] > self.at
                    and item[0]['id'] not in self.novig_reads]
        retained_ids = {item[0]['id'] for item in retained}
        old_reads = {identity: checked for identity, checked in previous.novig_reads.items()
                     if checked >= keep_removals_since or identity in retained_ids}
        self.novig_reads = old_reads | self.novig_reads
        self.groups = self._group_quotes(chain(self._quotes(), retained))
        self.blocks = _blocks(self.groups)
        self._overlay_blocks = None
        self._index_times()

    def with_novig(self, novig):
        """Apply complete or incremental Novig snapshots before ranking and counting."""
        if novig.novig_reads is None:
            checked = {item[0]['id'] for item in self._quotes() if item[0]['venue'] == 'novig'}
            updates = novig._quotes()
        else:
            checked = {identity for identity, at in novig.novig_reads.items() if at > self.at}
            updates = (item for item in novig._quotes() if item[0]['id'] in checked)
        value = object.__new__(DashboardSnapshot)
        value.packet = dict(self.packet, read_at=novig.packet['read_at'],
                            snapshot_version=f"{self.packet['snapshot_version']}-{novig.packet['snapshot_version']}")
        if 'novig_delivery' in novig.packet:
            value.packet['novig_delivery'] = novig.packet['novig_delivery']
        if novig.packet.get('novig_sampled'):
            value.packet['novig_sampled'] = True
        value.at, value.stake, value.schedule = novig.at, self.stake, self.schedule
        value.novig_reads = None
        value.novig_generations = {}
        pending = defaultdict(list)
        for item in updates:
            pending[_bet(item[0])].append(item)
        if self._overlay_blocks is None:
            self._overlay_blocks = self.blocks
            if len(set().union(*(block.bets for block in self.blocks))) != len(self.groups):
                self._overlay_blocks = _blocks(self._group_quotes(self._quotes()))
        value.blocks = [block.replace(checked, pending) for block in self._overlay_blocks]
        value._overlay_blocks = None
        value.blocks.extend(_blocks(list(pending.values())))
        value.groups = list(chain.from_iterable(block.groups for block in value.blocks))
        value._index_times()
        return value

    @staticmethod
    def _quote(row):
        price = row.pop('_posted_probability', None)
        # HTTP fixtures and saved legacy projections can supply the same field
        # in their display payload.
        price = price or row.get('posted', {}).get('native_price_probability')
        ev = row.get('calculation', {}).get('net_ev_ratio')
        authority = row.get('quote_authority') or {}
        book = reference = None
        if authority.get('environment') == 'production':
            if value := authority.get('book_valid_until'):
                book = stamp(value)
            if value := authority.get('reference_valid_until'):
                reference = stamp(value)
        elif row.get('venue') in net_win.VENUES and (row.get('liquidity') or {}).get('reference_valid_until'):
            reference = stamp(row['liquidity']['reference_valid_until'])
        # These identities and sort clocks are immutable for a revision.
        # A Novig wake should not parse the entire slate's timestamps again.
        kickoff = stamp(row['kickoff']) if row.get('kickoff') else None
        native = row.get('native_source', {})
        native_id = native.get('native_event_id')
        event = row.get('source_event_id') or row.get('canonical_game_id')
        member = stamp(row['member_start']) if row.get('member_start') else kickoff
        row['_closes_at'] = _closes_at(row, kickoff, member)
        row['_member'] = (f"{row['venue']}:{native_id}" if native_id else event, member)
        if market := native.get('native_market_id'):
            row['_market_key'] = (native_id, market)
        times = row.get('times', {})
        # Match the clock printed beside the price. An unchanged check
        # can advance observation age without being a new opportunity.
        age = ((None if row.get('venue') == 'novig' else times.get('confirmed_at'))
               or times.get('source_at') or times.get('received_at') or times.get('state_changed_at'))
        row['_age_clock'] = stamp(age).timestamp() if age else None
        return (row, kickoff, Fraction(price) if price else None,
                Fraction(ev) if ev is not None else None, book, reference)

    def quote_expiry_revision(self, at):
        return bisect_right(self.quote_expiries, at)

    def eligibility_revision(self, at, horizon):
        # The same publication can lose started games and gain distant games.
        return bisect_right(self.kickoffs, at), bisect_right(self.kickoffs, at + horizon)

    def _next_eligibility(self, at, horizon):
        left, right = self.eligibility_revision(at, horizon)
        if left == len(self.kickoffs):
            return None
        boundary = self.kickoffs[left]
        if right < len(self.kickoffs):
            boundary = min(boundary, self.kickoffs[right] - horizon)
        return boundary.isoformat()

    def select(self, sport, family, venue, *, view, offset, limit, horizon, search, sort,
               odds_min, odds_max, filter_odds, novig=None, at=None, current_book_first=False, pending_heads=None):
        view = 'ranked' if view in (None, '') else view
        upcoming = view == 'upcoming'
        ranked = view in ('upcoming', 'ranked')
        # "Latest saved snapshot" describes this publication as read. A
        # pending commit or a subsequent health change is not part of it.
        if view == 'all':
            at, novig, pending_heads = self.at, None, None
        elif at is None:
            at = self.at
        earliest, latest = dashboard_price(odds_max), dashboard_price(odds_min)
        until = at + horizon
        term = (search or '').casefold()
        schedule = [game for kickoff, game in self.schedule
                    if upcoming and at < kickoff <= until and (not sport or sport == game['league'])
                    and schedule_matches(game, search)]
        matching_members = {(member["event_id"], stamp(member["kickoff"]))
                            for game in schedule for member in game.get("members", ())}
        # A page can change without a new publication. Cache only membership,
        # ordering and counts for matching scopes between clock boundaries.
        # Health text, pagination and the visible quotes are rendered anew.
        ask_first = current_book_first and upcoming and sort is None
        key = (ask_first, sport, family, venue, view, term, sort, odds_min, odds_max, filter_odds,
               bool(schedule), matching_members if term else None,
               (novig or {}).get('unknown'), (novig or {}).get('interrupted_through'),
               (novig or {}).get('reference_interrupted_through'),
               (novig or {}).get('rejected_events'))
        represented, options, candidates = set(), [], []
        book_markets = defaultdict(dict)
        known_markets = defaultdict(set)
        last_priced = {}
        totals = Counter()
        for block in self.blocks:
            # A newer exact commit may have crossed this read. Hide only
            # affected revisions, including alternatives, before ranking.
            pending = (frozenset((cid, pending_heads[cid]) for cid in block.offers.intersection(pending_heads))
                       if pending_heads else frozenset())
            selection = (key, pending, bisect_right(block.expiries, at),
                         bisect_right(block.kickoffs, at), bisect_right(block.kickoffs, until))
            if block.cache is None or block.cache[0] != selection:
                result = self._match(block.groups, sport, family, venue, view, term, sort, earliest, latest,
                                     filter_odds, schedule, matching_members, novig, at, until, ranked, pending_heads, ask_first)
                block.cache = selection, result
            members, matches, positive, known, books, last, counts = block.cache[1]
            totals.update(counts)
            represented.update(members)
            options.append(matches)
            candidates.extend(positive)
            for name, keys in known.items():
                known_markets[name].update(keys)
            for name, deadlines in books.items():
                bucket = book_markets[name]
                for market, deadline in deadlines.items():
                    bucket[market] = max(bucket.get(market, ''), deadline)
            for name, clock in last.items():
                last_priced[name] = max(last_priced.get(name, ''), clock)
        # Age keys are simple timestamps. A direct sort avoids walking the
        # heap through every prior page when inspecting the oldest records.
        if sort:
            ordered = sorted(chain.from_iterable(options), key=itemgetter(0))
        else:
            # Merge ranked blocks only through this page. Counts and
            # arrivals still cover every side in the eligibility window.
            ordered = merge(*options, key=itemgetter(0))
        rows = []
        for _, group in islice(ordered, offset, offset + limit):
            first, *others = [
                _display(row, view, ev, outside)
                for row, _, ev, outside, _, _ in group]
            rows.append(dict(first, other_quotes=others))

        venue_books = []
        venue_summary = []
        for original in self.packet.get('venue_books', ()):
            name, access = original['venue'], original['access']
            expiries = Counter(book_markets[name].values())
            scope_access = dict(access, leagues={key: reason for key, reason in access['leagues'].items()
                                                 if not sport or key == sport})
            if name == 'novig' and novig:
                scope_access = _novig_access(scope_access, novig)
            venue_books.append(dict(original, known_markets=len(known_markets[name]), access=scope_access,
                                    last_priced_book_received_at=last_priced.get(name),
                                    expiries=[dict(at=at, count=count) for at, count in sorted(expiries.items())]))
            venue_summary.append(dict(venue=name, confirmed_priced_markets=len(book_markets[name]),
                                      next_expiry_at=min(expiries, default=None)))
        schedule, schedule_only = schedule_display(schedule, represented, represented_only=bool(family or venue))
        coverage = {key: totals[key] for key in ('priced', 'in_odds_range', 'at_price_minimum',
                                                 'current_reference', 'modeled', 'execution_recheck')}
        if ranked:
            coverage.update(priced_with_ev=totals['priced_with_ev'],
                            rank_exclusions={key[1]: value for key, value in totals.items()
                                             if isinstance(key, tuple) and key[0] == 'excluded'})
        return dict(
            self.packet, rows=rows, total=sum(map(len, options)), offset=offset, stored_offers=totals['stored_offers'],
            live_total=totals['live_total'],
            filters=dict(min_depth_usd=str(self.stake),
                         odds_min=odds_min, odds_max=odds_max) if ranked else None,
            valuation_coverage=coverage,
            availability=dict(price_available=bool(totals['priced']), inputs_unavailable=bool(totals['unavailable']),
                              pull_incomplete=False, reference_interrupted=bool(
                                  (novig or {}).get('reference_interrupted')
                                  or self.packet.get('availability', {}).get('reference_interrupted'))),
            scheduled_games=schedule, schedule_only=schedule_only,
            next_eligibility_at=None if view == 'all' else self._next_eligibility(at, horizon),
            positive_offers=[_arrival(row) for row in candidates],
            venue_books=venue_books,
            confirmed_venue_books=dict(scope=dict(sport=sport, family=family,
                                                     horizon_seconds=int(horizon.total_seconds())),
                                       read_at=self.packet['read_at'], venues=venue_summary),
        )

    def _match(self, groups, sport, family, venue, view, term, sort, earliest, latest,
               filter_odds, schedule, matching_members, novig, at, until, ranked, pending_heads, ask_first):
        represented, options, candidates = set(), [], []
        book_markets = defaultdict(dict)
        known_markets = defaultdict(set)
        last_priced = {}
        counts = Counter()
        priced = modeled = rechecks = in_range = at_size = referenced = visible_offers = unavailable = 0
        for group in groups:
            kept = []
            for row, kickoff, price, ev, book, reference in group:
                if pending_heads and row['id'] in pending_heads and pending_heads[row['id']] != row.get('revision'):
                    continue
                if row['_closes_at'] and row['_closes_at'] <= at:
                    continue
                if (kickoff and kickoff > until or sport and row.get('league') != sport
                        or family and row.get('family') != family):
                    continue
                if term and row['_member'] not in matching_members and not _search(
                        term, row.get('game'), row.get('source_event_id') or row.get('canonical_game_id'),
                        row.get('native_source', {}).get('native_event_id')):
                    continue
                if novig and _unconfirmed_novig(row, novig):
                    row, ev = _unconfirm_novig(row), None
                # Execution can expire while both comparison inputs stand.
                # Recheck the independent reference even after book expiry.
                expired = bool(book and book <= at and not row.get('last_seen')
                               and row.get('book_status') not in ('withdrawn', 'needs_recheck'))
                interrupted = _reference_interruption(row, novig) if reference and novig else None
                if expired or reference and reference <= at or interrupted:
                    row = _apply_deadlines(row, at, interrupted=interrupted)
                    if row.get('upcoming_unranked'):
                        ev = None
                fresh = row.get('book_status') == 'fresh'
                if market_key := row.get('_market_key'):
                    known_markets[row['venue']].add(market_key)
                    authority = row.get('quote_authority') or {}
                    deadline = (authority.get('book_valid_until') if authority.get('environment') == 'production'
                                else None) or row.get('eligible_until')
                    if fresh and price and deadline and not expired:
                        books = book_markets[row['venue']]
                        books[market_key] = max(books.get(market_key, ''), deadline)
                    saved = row.get('saved_price') or {}
                    if fresh and price or saved.get('odds'):
                        received = row.get('times', {}).get('received_at') if fresh else saved.get('as_of')
                        if received:
                            last_priced[row['venue']] = max(last_priced.get(row['venue'], ''), received)
                if venue and row.get('venue') != venue:
                    continue
                if schedule:
                    represented.add(row['_member'])
                visible_offers += 1
                unavailable += bool(row.get('_valuation_unavailable'))
                in_band = in_odds_range(price, earliest, latest)
                has_ask = bool(fresh and price)
                priced += has_ask
                in_range += bool(fresh and in_band)
                available = ev is not None and not row.get('upcoming_unranked') and not row.get('eligibility_reason')
                rechecks += expired or row.get('eligibility_reason') == BOOK_EXPIRED
                supported = row.get('liquidity', {}).get('best_level_purchase_usd')
                enough = fresh and in_band and supports_stake(supported, self.stake)
                if available and has_ask and in_band and not enough:
                    reason = 'displayed_size_unknown' if supported is None else 'below_minimum_size'
                    row = dict(row, eligibility_reason=reason)
                    available = False
                at_size += enough
                referenced += bool(enough and row.get('display', {}).get('fair_odds') and not row.get('fair_is_saved'))
                # Use every side in the selected scope, including other venues
                # in the same bet and rows on subsequent pages. An observed EV
                # can still be excluded by the odds range or displayed size.
                if ranked:
                    if has_ask and ev is not None and not row.get('_valuation_unavailable'):
                        counts['priced_with_ev'] += 1
                    if not has_ask:
                        counts['excluded', 'no_price'] += 1
                    elif not in_band:
                        counts['excluded', 'price'] += 1
                    elif not available:
                        counts['excluded', comparison_gap(row)] += 1
                if ((ranked and filter_odds and not in_band) or
                        (view == 'ranked' and not (available and in_band)) or
                        (view == 'fresh' and not (fresh and price)) or
                        (view == 'unavailable' and not (fresh and price and row.get('_valuation_unavailable')))):
                    continue
                ordered = available and in_band and ranked
                modeled += bool(ordered)
                kept.append((row, kickoff, ev if ordered else None, price is not None and not in_band, expired, has_ask))
                if ordered and ev > 0:
                    candidates.append(row)
            if kept:
                if len(kept) > 1:
                    kept.sort(key=lambda item: _order(item, view, sort))
                priority = _order(kept[0], view, sort)
                if ask_first:
                    # A current ask can have no exact reference, or exactly zero EV.
                    priority = (not any(item[5] for item in kept), priority)
                options.append((priority, kept))
                counts['live_total'] += kept[0][2] is not None
        if not sort:
            options.sort(key=itemgetter(0))
        counts.update(priced=priced, modeled=modeled, execution_recheck=rechecks, in_odds_range=in_range,
                      at_price_minimum=at_size, current_reference=referenced, stored_offers=visible_offers,
                      unavailable=unavailable)
        return represented, options, candidates, known_markets, book_markets, last_priced, counts


def _order(item, view, sort):
    row, kickoff, ev, _, expired, _ = item
    if sort in ('newest', 'oldest'):
        age = row['_age_clock']
        clock = age or 0
        return ev is None, age is None, -clock if sort == 'newest' else clock, row['id']
    kickoff = kickoff.timestamp() if kickoff else 0
    if view == 'all':
        return kickoff, row.get('line_role') != 'main', row['id']
    return (ev is None, -ev if ev is not None else 0, kickoff,
            row.get('line_role') != 'main' if ev is None else False,
            row.get('book_status') != 'fresh' if ev is None else False, row['id'])


def _arrival(row):
    # Novig delivery reconciles current quantities against saved_price by
    # revision, including arrivals that also appear in this page's rows.
    if row.get('venue') == 'novig':
        return _display(row, 'upcoming', True, False)
    # Positive arrivals cover every page. Keep exact current sizing and
    # clocks, without duplicating liquidity as dashboard_depth or including
    # unrelated historical witnesses for each off-page offer.
    return {key: value for key, value in row.items()
            if not key.startswith(('_', 'saved_'))
            and key not in ('dashboard_depth', 'reference_keys', 'last_calculation')}


def _display(row, view, ev, outside):
    value = {key: item for key, item in row.items()
             if not key.startswith('_') and (view == 'all' or key != 'saved_quote')}
    if view == 'upcoming':
        value['upcoming_unranked'] = ev is None
        if outside:
            value['eligibility_reason'] = 'odds_outside_range'
    else:
        value.pop('upcoming', None)
        value.pop('upcoming_unranked', None)
    if ev is not None and 'liquidity' in value:
        value['dashboard_depth'] = value['liquidity']
    return value


DEFAULT_VIEW = dict(view='upcoming', offset=0, limit=50, horizon=timedelta(hours=24),
                    search=None, sort=None, odds_min=DASHBOARD_ODDS_MIN, odds_max=DASHBOARD_ODDS_MAX, filter_odds=False)


def _unconfirmed_novig(row, novig):
    if row.get('venue') != 'novig' or row.get('book_status') != 'fresh':
        return False
    confirmed = row.get('times', {}).get('confirmed_at')
    return novig.get('unknown') or bool(novig.get('interrupted_through') and (
        not confirmed or stamp(confirmed) <= stamp(novig['interrupted_through'])))


def _unconfirm_novig(row):
    value = dict(row, book_status='needs_recheck', eligibility_reason=BOOK_GAP, upcoming_unranked=True,
                 display=dict(row['display'], net_ev=None), liquidity=unknown(BOOK_GAP),
                 calculation=dict(row['calculation'], status='unavailable', net_ev_ratio=None,
                                  net_ev_percent=None, reason=BOOK_GAP))
    value.pop('ranked_until', None)
    value.pop('dashboard_depth', None)
    if not value.get('last_calculation') and row['liquidity'].get('modeled_net_ev') is not None:
        value['last_calculation'] = stored_calculation(row, row['liquidity'], row['calculation'])
    if authority := row.get('quote_authority'):
        value['quote_authority'] = dict(authority, eligible=False, reason=BOOK_GAP)
    return value


def _novig_access(access, novig):
    health = novig.get('health') or ({'state': 'unavailable'} if novig.get('unknown') else {})
    return dict(access, activity={**access.get('activity', {}), **health})


def apply_saved_availability(packet, at):
    """Disk contains a wide page without subsequent narrow withdrawals.

    Preserve historical evidence and other venues. Only a new database
    read can restore a Novig ask, even if venue health is already known.
    """
    def retained(quote):
        if quote.get('venue') in net_win.VENUES and quote.get('native_source'):
            return (quote.get('calculation') or {}).get('version') == net_win.VERSION
        return quote.get('venue') != 'novig' or quote.get('book_status') in ('expired', 'withdrawn')

    rows = []
    for row in packet['rows']:
        quotes = [item for item in (row, *row.get('other_quotes', ())) if retained(item)]
        if quotes:
            rows.append(dict(quotes[0], other_quotes=quotes[1:]))
    retained_quotes = [quote for row in rows for quote in (row, *row['other_quotes'])]
    identities = {quote['id'] for quote in retained_quotes}
    starts = (stamp(item[key]) for item in chain(retained_quotes, packet.get('scheduled_games', ()))
              for key in ('kickoff', 'member_start', 'source_start') if item.get(key))
    next_start = min((start for start in starts if start > at), default=None)
    # The saved page has no membership beyond the landing page. Do not
    # report its full-slate counts while the first current read is pending.
    return dict(packet, rows=rows, total=len(rows),
                stored_offers=len(retained_quotes), next_eligibility_at=next_start.isoformat() if next_start else None,
                live_total=sum(not row.get('upcoming_unranked') for row in rows),
                valuation_coverage=None, confirmed_venue_books={},
                venue_books=[row for row in packet.get('venue_books', ()) if row['venue'] != 'novig'],
                positive_offers=[row for row in packet.get('positive_offers', ())
                                 if row['id'] in identities and row.get('venue') != 'novig' and retained(row)])


def _reference_interruption(row, availability):
    through = availability.get('reference_interrupted_through')
    checked = ((row.get('quote_authority') or {}).get('reference_checked_at')
               if row.get('venue') not in net_win.VENUES else row.get('reference_checked_at'))
    from app.storage.native_trading_eligibility import rejected_reference

    if through and (not checked or stamp(checked) <= stamp(through)):
        return 'reference_source_interrupted'
    if rejected_reference(availability, row.get('source_event_id'), checked):
        return 'reference_update_rejected'
    return None


def _apply_deadlines(row, at, *, interrupted=None):
    authority = row.get('quote_authority') or {}
    model = (row.get('liquidity') or {}).get('price_model')
    if not model and authority.get('environment') != 'production':
        return row
    book, reference = authority.get('book_valid_until'), authority.get('reference_valid_until')
    if model:
        reference = row['liquidity'].get('reference_valid_until')
    reason = expiry_reason(at=at, book_valid_until=book, reference_valid_until=reference)
    if interrupted:
        reason = interrupted
    if not reason:
        return row
    if not model and not row.get('last_seen') and row.get('book_status') not in ('withdrawn', 'needs_recheck'):
        if authority.get('eligible') or authority.get('reason') != reason:
            row = dict(row, quote_authority=dict(authority, eligible=False, reason=reason))
    if not interrupted and (not reference or stamp(reference) > at):
        return row
    reason = interrupted or 'reference_stale'
    if row.get('display', {}).get('fair_odds') or row.get('saved_reference'):
        row = dict(row, fair_is_saved=True, reference_status='last_known')
        if saved := row.get('saved_reference'):
            row['saved_reference'] = dict(saved, valid_until=None)
    if row.get('book_status') in ('withdrawn', 'needs_recheck') or row.get('last_seen'):
        return row

    # A quote can carry an observed ask without a current book or fair odds.
    # Keep the exact price/calculation evidence and remove its authority to rank.
    display, calculation = row.get('display', {}), row['calculation']
    # A stale sportsbook cannot turn an empty or thin book into a
    # different venue state. Retain the original price limitation.
    value = dict(row, eligibility_reason=row.get('eligibility_reason') or reason,
                 upcoming_unranked=True, _valuation_unavailable=True,
                 display=dict(display, net_ev=None),
                 calculation=dict(calculation, status='unavailable', reason=reason, net_ev_ratio=None,
                                  net_ev_percent=None))
    value.pop('ranked_until', None)
    value.pop('dashboard_depth', None)
    net = calculation.get('net_ev_ratio')
    if net is not None and not row.get('last_calculation'):
        value['last_calculation'] = dict(
            {key: row[key] for key in ('id', 'market_id', 'pull_id', 'revision', 'venue') if key in row},
            net_ev_percent=str(Fraction(net) * 100), calculated_at=calculation.get('as_of'),
            basis_usd=calculation.get('basis_usd'), posted_odds=display.get('posted_odds'), evidence_available=True,
        )
    value['liquidity'] = dict(row.get('liquidity') or {}, modeled_net_ev=None, eligible=False,
                              supported_eligible=False, reason=reason)
    if model:
        value['liquidity'].update(qualifies=False, modeled_expected_profit_usd=None, reference_valid_until=None)
        if value.get('last_calculation'):
            value['last_calculation'] = dict(value['last_calculation'], target_profit_usd=row['liquidity']['target_profit_usd'])
    return value


def apply_saved_deadlines(packet, at):
    """Expire the prepared landing page while an in-memory worktable builds."""
    def upcoming(row):
        start = _closes_at(row, stamp(row['kickoff']) if row.get('kickoff') else None,
                           stamp(row['member_start']) if row.get('member_start') else None)
        return start is None or at < start

    rows = []
    for row in packet['rows']:
        quotes = [_apply_deadlines(item, at) for item in (row, *row.get('other_quotes', ())) if upcoming(item)]
        if not quotes:
            continue
        quotes.sort(key=lambda item: bool(item.get('upcoming_unranked')))
        rows.append(dict(_display(quotes[0], 'upcoming', None if quotes[0].get('upcoming_unranked') else True, False),
                         other_quotes=[_display(item, 'upcoming', None if item.get('upcoming_unranked') else True, False)
                                       for item in quotes[1:]]))
    rows.sort(key=lambda row: bool(row.get('upcoming_unranked')))
    positives = [updated for row in packet.get('positive_offers', ()) if upcoming(row)
                 and not (updated := _apply_deadlines(row, at)).get('upcoming_unranked')]
    earliest = packet.get('quote_recheck_at')
    legacy_frame = 'quote_recheck_at' not in packet
    if legacy_frame or (earliest and stamp(earliest) <= at):
        # Only the selected page is stored here. The full-scope coverage
        # counters are recomputed by the worktable after startup.
        packet = dict(packet, valuation_coverage=None, confirmed_venue_books={})
    if legacy_frame:
        # Older venue buckets used kickoff instead of the book deadline.
        packet = dict(packet, venue_books=[])
    return dict(packet, rows=rows, positive_offers=positives,
                scheduled_games=[game for game in packet.get('scheduled_games', ()) if upcoming(game)],
                schedule_only=[game for game in packet.get('schedule_only', ()) if upcoming(game)],
                live_total=sum(not row.get('upcoming_unranked') for row in rows))


def page_etag(version, selection):
    return version + '-' + hashed(selection)[:16]
